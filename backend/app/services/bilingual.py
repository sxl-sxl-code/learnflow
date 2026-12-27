"""Local keyword translation for literature search. No external translation requests."""
import asyncio
from functools import lru_cache
import logging
from pathlib import Path
import re
from threading import Lock

HAN = re.compile(r"[一-鿿]")
PAIRS = {
    "扩散模型": "diffusion models", "大语言模型": "large language models",
    "图神经网络": "graph neural networks", "联邦学习": "federated learning",
    "强化学习": "reinforcement learning", "检索增强生成": "retrieval augmented generation",
    "机器学习": "machine learning", "深度学习": "deep learning",
    "深度强化学习": "deep reinforcement learning", "生成式人工智能": "generative AI",
    "多模态情感分析": "multimodal sentiment analysis", "多模态情绪识别": "multimodal emotion recognition",
    "遥感图像变化检测": "remote sensing image change detection", "图像超分辨率重建": "image super-resolution",
    "大模型幻觉检测": "LLM hallucination detection", "暴露偏差": "exposure bias",
    "对比学习": "contrastive learning", "自监督学习": "self-supervised learning",
    "流匹配": "flow matching", "目标检测": "object detection", "自然语言处理": "natural language processing",
    "医学图像分割": "medical image segmentation", "知识图谱": "knowledge graph",
    "人工智能": "artificial intelligence", "计算机视觉": "computer vision",
    "语义分割": "semantic segmentation", "情感分析": "sentiment analysis",
    "时间序列预测": "time series forecasting", "图像生成": "image generation",
    "卷积神经网络": "convolutional neural networks", "推荐系统": "recommender systems",
    "图像分类": "image classification", "多模态大语言模型": "multimodal large language models",
}
TERMS = {**PAIRS, **{v.casefold(): k for k, v in PAIRS.items()},
         "大模型": "large language models", "llm": "大语言模型", "llms": "大语言模型",
         "rag": "检索增强生成", "diffusion model": "扩散模型", "large language model": "大语言模型",
         "多模态情感识别": "multimodal emotion recognition"}
ROOT = Path(__file__).resolve().parents[3] / "configs" / "translation"
_lock = Lock()


@lru_cache(maxsize=2)
def _engine(lang):
    import ctranslate2
    import sentencepiece

    folder = ROOT / lang
    tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(folder / "sentencepiece.model"))
    model = ctranslate2.Translator(str(folder / "model"), device="cpu", intra_threads=2)
    return tokenizer, model


@lru_cache(maxsize=512)
def _infer(q, lang):
    try:
        with _lock:
            tokenizer, model = _engine(lang)
            tokens = tokenizer.encode(q, out_type=str)
            out = model.translate_batch([tokens], beam_size=4, max_decoding_length=80)[0]
            text = "".join(out.hypotheses[0]).replace("▁", " ").strip(" .。")
    except (ImportError, OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).warning("Local keyword translation unavailable (%s)", lang)
        return None
    if not text or len(text) > 200 or text.casefold() == q.casefold():
        return None
    if bool(HAN.search(text)) != (lang == "en_zh") or not re.search(r"[a-zA-Z一-鿿]", text):
        return None
    return text


async def translate(q):
    key = q.strip().casefold()
    if key in TERMS:
        return TERMS[key]
    if len(key) > 200 or not re.search(r"[a-zA-Z一-鿿]", key):
        return None
    lang = "zh_en" if HAN.search(q) else "en_zh"
    if not (ROOT / lang / "model/model.bin").is_file():
        return None
    return await asyncio.to_thread(_infer, q, lang)


async def english(q):
    if HAN.search(q):
        return await translate(q) or q
    return q
