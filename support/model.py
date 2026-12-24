"""Локальный выбор инструмента с ограничением множества допустимых ответов."""

import json
from time import perf_counter

from .setup import MODEL

CONTEXT = 1024
MAX_OUTPUT = 12


class Limit(Exception):
    pass


class LocalModel:
    def __init__(self):
        if not MODEL.exists():
            raise SystemExit("Сначала выполните python -m support.setup")
        from llama_cpp import Llama

        self.llm = Llama(
            model_path=str(MODEL),
            n_ctx=CONTEXT,
            n_batch=128,
            n_threads=4,
            n_threads_batch=4,
            n_gpu_layers=0,
            use_mmap=True,
            verbose=False,
        )

    def choose(self, prompt: str, options: tuple[str, ...], seed: int):
        from llama_cpp import LlamaGrammar

        tokens = self.llm.tokenize(prompt.encode(), add_bos=False, special=False)
        if len(tokens) + MAX_OUTPUT > CONTEXT:
            raise Limit
        rule = "root ::= " + " | ".join(json.dumps(k, ensure_ascii=False) for k in options)
        grammar = LlamaGrammar.from_string(rule, verbose=False)
        start = perf_counter()
        ans = self.llm.create_completion(
            prompt=tokens, grammar=grammar, seed=seed, temperature=0.25, max_tokens=MAX_OUTPUT
        )
        choice = ans["choices"][0]["text"].strip()
        if choice not in options:
            raise Limit
        return dict(
            choice=choice,
            options=list(options),
            seed=seed,
            input=ans["usage"]["prompt_tokens"],
            output=ans["usage"]["completion_tokens"],
            ms=round((perf_counter() - start) * 1000, 2),
        )
