# Speech and search model comparison

Scripts behind the speech-to-text and search measurements in
[MODEL_REGISTRY.md](../../../MODEL_REGISTRY.md#speech-to-text). They compare the models Virelo runs
(Whisper large-v3-turbo, BGE-M3, bge-reranker-v2-m3) with newer candidates (Qwen3-ASR, Qwen3-Embedding,
Qwen3-Reranker) on public test sets, on a running GPU install, without touching the live services.

```sh
# 1. models (the candidates are not in the catalog)
for m in Qwen/Qwen3-ASR-1.7B Qwen/Qwen3-ASR-0.6B Qwen/Qwen3-Embedding-0.6B tomaarsen/Qwen3-Reranker-0.6B-seq-cls; do
  ./infrastructure/install/stack.sh run --rm --no-deps migrate virelo-cli models pull "$m" --exclude README.md
done
# 2. data, container, runs (results under $EVAL_ROOT, default ~/virelo-eval)
infrastructure/inference/eval/run.sh fetch
infrastructure/inference/eval/run.sh setup
infrastructure/inference/eval/run.sh asr
infrastructure/inference/eval/run.sh search
infrastructure/inference/eval/run.sh clean
```

- The evaluation container and the TEI containers run on GPU `$EVAL_GPU` (default 1), on their own
  `virelo-eval` network. Only the speech-service steps join `virelo_backend`, to call the real speech service.
- `asr`: 40 LibriSpeech test-clean clips (English) and 40 FLEURS test clips each for Hindi, German and
  Chinese. WER after Unicode normalisation with punctuation removed; CER for Chinese. Qwen3-ASR runs twice:
  directly on whole clips, and through the speech service (`service-qwen3`, needs Qwen3-ASR-1.7B installed),
  which is what Virelo users get.
- `search`: MIRACL (MTEB hard-negatives dev set, up to 200 queries each) in English, German, Hindi and
  Chinese, and SciFact. nDCG@10. The rerankers re-order BGE-M3's top 20: a simpler version of
  Virelo's knowledge search, which reranks up to 40 candidates from dense and keyword search
  combined and keeps 8.
- TEI 1.10 cannot serve Qwen3-Reranker (a Qwen3 classifier), so `search` scores it with transformers in
  the evaluation container; its speed is not comparable with the TEI reranker's.
- Speed figures: one clip per request or call, so neither engine batches. Whisper runs on CTranslate2,
  Qwen3-ASR on transformers.
