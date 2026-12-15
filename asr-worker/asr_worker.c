/*
 * asr-worker: keeps a sherpa-onnx offline recognizer loaded and answers requests over stdin/stdout.
 * No network socket is opened (the voice input stays inside this PC).
 *
 * Arguments (key=value): tokens= threads= nemo_ctc= encoder= decoder= joiner= decoding=
 *   hotwords_file= hotwords_score= max_active_paths= blank_penalty=
 *   qwen3_conv= qwen3_encoder= qwen3_decoder= qwen3_tokenizer= qwen3_hotwords= qwen3_max_new_tokens=
 *
 * Request  (stdin, binary): int32 sample_rate, int32 num_samples, float32 samples[num_samples]
 *          num_samples < 0 means "quit".
 * Response (stdout): one UTF-8 line with the recognized text (newlines replaced by spaces).
 * The line "READY" is printed once the model is loaded.
 */
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sherpa-onnx/c-api/c-api.h"

static const char *arg(int argc, char **argv, const char *key) {
  size_t n = strlen(key);
  for (int i = 1; i < argc; ++i) {
    if (strncmp(argv[i], key, n) == 0 && argv[i][n] == '=') return argv[i] + n + 1;
  }
  return NULL;
}

static int read_all(void *buf, size_t size) {
  size_t got = 0;
  while (got < size) {
    size_t r = fread((char *)buf + got, 1, size - got, stdin);
    if (r == 0) return 0;
    got += r;
  }
  return 1;
}

/* Windows passes argv in the ANSI code page; take the UTF-16 command line and convert it to UTF-8
 * so Japanese hotwords and paths reach sherpa-onnx intact. */
static char **utf8_argv(int argc, wchar_t **wargv) {
  char **out = (char **)calloc((size_t)argc + 1, sizeof(char *));
  if (!out) return NULL;
  for (int i = 0; i < argc; ++i) {
    int n = WideCharToMultiByte(CP_UTF8, 0, wargv[i], -1, NULL, 0, NULL, NULL);
    out[i] = (char *)malloc((size_t)(n > 0 ? n : 1));
    if (!out[i]) return NULL;
    if (n <= 0 || !WideCharToMultiByte(CP_UTF8, 0, wargv[i], -1, out[i], n, NULL, NULL)) out[i][0] = '\0';
  }
  return out;
}

int wmain(int argc, wchar_t **wargv) {
  char **argv = utf8_argv(argc, wargv);
  if (!argv) {
    fprintf(stderr, "out of memory\n");
    return 2;
  }
  _setmode(_fileno(stdin), _O_BINARY);
  _setmode(_fileno(stdout), _O_BINARY);

  SherpaOnnxOfflineRecognizerConfig c;
  memset(&c, 0, sizeof(c));
  c.feat_config.sample_rate = 16000;
  c.feat_config.feature_dim = 80;
  c.model_config.tokens = arg(argc, argv, "tokens");
  const char *threads = arg(argc, argv, "threads");
  c.model_config.num_threads = threads ? atoi(threads) : 4;
  c.model_config.provider = "cpu";
  c.model_config.modeling_unit = "cjkchar";
  c.model_config.nemo_ctc.model = arg(argc, argv, "nemo_ctc");
  c.model_config.transducer.encoder = arg(argc, argv, "encoder");
  c.model_config.transducer.decoder = arg(argc, argv, "decoder");
  c.model_config.transducer.joiner = arg(argc, argv, "joiner");
  c.model_config.qwen3_asr.conv_frontend = arg(argc, argv, "qwen3_conv");
  c.model_config.qwen3_asr.encoder = arg(argc, argv, "qwen3_encoder");
  c.model_config.qwen3_asr.decoder = arg(argc, argv, "qwen3_decoder");
  c.model_config.qwen3_asr.tokenizer = arg(argc, argv, "qwen3_tokenizer");
  c.model_config.qwen3_asr.hotwords = arg(argc, argv, "qwen3_hotwords");
  const char *mnt = arg(argc, argv, "qwen3_max_new_tokens");
  if (mnt) c.model_config.qwen3_asr.max_new_tokens = atoi(mnt);
  const char *dm = arg(argc, argv, "decoding");
  c.decoding_method = dm ? dm : "greedy_search";
  const char *map = arg(argc, argv, "max_active_paths");
  c.max_active_paths = map ? atoi(map) : 4;
  c.hotwords_file = arg(argc, argv, "hotwords_file");
  const char *hs = arg(argc, argv, "hotwords_score");
  c.hotwords_score = hs ? (float)atof(hs) : 1.5f;
  const char *bp = arg(argc, argv, "blank_penalty");
  c.blank_penalty = bp ? (float)atof(bp) : 0.0f;

  const SherpaOnnxOfflineRecognizer *rec = SherpaOnnxCreateOfflineRecognizer(&c);
  if (!rec) {
    fprintf(stderr, "failed to create recognizer\n");
    return 1;
  }
  fputs("READY\n", stdout);
  fflush(stdout);

  float *samples = NULL;
  int32_t cap = 0;
  for (;;) {
    int32_t head[2];
    if (!read_all(head, sizeof(head))) break;
    if (head[1] < 0) break;
    if (head[1] > cap) {
      float *p = (float *)realloc(samples, sizeof(float) * (size_t)head[1]);
      if (!p) {
        fprintf(stderr, "out of memory\n");
        return 2;
      }
      samples = p;
      cap = head[1];
    }
    if (head[1] > 0 && !read_all(samples, sizeof(float) * (size_t)head[1])) break;

    const SherpaOnnxOfflineStream *s = SherpaOnnxCreateOfflineStream(rec);
    SherpaOnnxAcceptWaveformOffline(s, head[0], samples, head[1]);
    SherpaOnnxDecodeOfflineStream(rec, s);
    const SherpaOnnxOfflineRecognizerResult *r = SherpaOnnxGetOfflineStreamResult(s);
    const char *text = (r && r->text) ? r->text : "";
    for (const char *q = text; *q; ++q) fputc((*q == '\n' || *q == '\r') ? ' ' : *q, stdout);
    fputc('\n', stdout);
    fflush(stdout);
    if (r) SherpaOnnxDestroyOfflineRecognizerResult(r);
    SherpaOnnxDestroyOfflineStream(s);
  }
  free(samples);
  SherpaOnnxDestroyOfflineRecognizer(rec);
  return 0;
}
