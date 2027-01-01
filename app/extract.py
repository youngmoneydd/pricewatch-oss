"""Текст из PDF и картинок (скриншотов).

Работает через системные утилиты, без Python-зависимостей:
  pdftotext / pdftoppm (poppler-utils) и tesseract (tesseract-ocr + tesseract-ocr-rus).
В Docker-образе они ставятся автоматически (см. Dockerfile).
"""
import logging
import os
import shutil
import subprocess
import tempfile
import threading

log = logging.getLogger("extract")

MAX_BYTES = 20 * 1024 * 1024  # Telegram Bot API всё равно не отдаёт файлы больше 20 МБ
MAX_PDF_PAGES = 5
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic")


class ExtractError(Exception):
    """Сообщение для пользователя, почему файл не прочитался."""


def kind_of(filename="", mime=""):
    name, mime = (filename or "").lower(), (mime or "").lower()
    if mime == "application/pdf" or name.endswith(".pdf"):
        return "pdf"
    if mime.startswith("image/") or name.endswith(IMAGE_EXT):
        return "image"
    return None


def _run(args, timeout=90):
    r = subprocess.run(args, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"{args[0]}: {r.stderr.decode(errors='replace')[:300]}")
    return r.stdout.decode(errors="replace")


def _need(tool):
    if not shutil.which(tool):
        raise ExtractError("Чтение файлов на сервере не настроено (нет %s). "
                           "Пересоберите бота: docker compose up -d --build" % tool)


# Варианты распознавания скриншота: (длинная сторона картинки в px, режим разметки tesseract).
# Разметка колонок у tesseract капризна: один и тот же скриншот при одном масштабе читается
# чисто, при другом левая и правая колонки склеиваются в строку. Поэтому пробуем несколько
# вариантов и берём тот, из которого удалось достать больше данных о брони.
OCR_VARIANTS = ((2000, 3), (2800, 3), (2000, 4))


def prepare_image(path, out_path, long_side):
    """Серый цвет и крупнее: Telegram сжимает фото до 1280 px, и мелкий русский текст
    без этого распознаётся латинским мусором («3 nexa6pa» вместо «3 декабря»)."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return path
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("L")
            k = long_side / max(im.size)
            if k > 1:
                im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
            im.save(out_path)
        return out_path
    except Exception:
        log.warning("не подготовил картинку, распознаю как есть", exc_info=True)
        return path


GOOD_ENOUGH = 19  # parser.score_text: обязательные поля и почти все остальные найдены — дальше не пробуем
_ocr_lock = threading.Semaphore(1)  # распознавание тяжёлое: на маленьком сервере — по одному файлу


def ocr_image(path, score=None):
    """Текст со скриншота. score(text) → число: чем больше, тем лучше распознано."""
    _need("tesseract")
    best, best_score = "", None
    with tempfile.TemporaryDirectory() as tmp:
        for i, (side, psm) in enumerate(OCR_VARIANTS):
            img = prepare_image(path, os.path.join(tmp, f"v{i}.png"), side)
            text = _run(["tesseract", img, "stdout", "-l", "rus+eng", "--psm", str(psm)])
            if score is None:
                return text
            sc = score(text)
            if best_score is None or sc > best_score:
                best, best_score = text, sc
            if sc >= GOOD_ENOUGH:
                break
    return best


def pdf_text(path, score=None):
    _need("pdftotext")
    text = _run(["pdftotext", "-layout", "-l", str(MAX_PDF_PAGES), path, "-"])
    if len(text.strip()) >= 40:
        return text
    # PDF без текстового слоя (скан, «печать в картинку») — распознаём страницы
    _need("pdftoppm")
    with tempfile.TemporaryDirectory() as tmp:
        _run(["pdftoppm", "-r", "250", "-png", "-l", str(MAX_PDF_PAGES), path, os.path.join(tmp, "p")])
        pages = sorted(f for f in os.listdir(tmp) if f.endswith(".png"))
        return "\n".join(ocr_image(os.path.join(tmp, f), score) for f in pages)


def extract_text(data, kind, score=None):
    """bytes файла → текст. Бросает ExtractError с понятным текстом.
    score — оценка качества текста (см. parser.score_text), чтобы выбрать лучший вариант распознавания."""
    if len(data) > MAX_BYTES:
        raise ExtractError("Файл слишком большой (больше 20 МБ).")
    suffix = ".pdf" if kind == "pdf" else ".img"
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(data)
        f.flush()
        try:
            with _ocr_lock:
                text = pdf_text(f.name, score) if kind == "pdf" else ocr_image(f.name, score)
        except ExtractError:
            raise
        except Exception:
            log.exception("extract %s failed", kind)
            raise ExtractError("Не получилось прочитать файл.")
    # чистим мусор OCR: пустые строки и пробелы
    lines = [" ".join(l.split()) for l in text.splitlines()]
    text = "\n".join(l for l in lines if l)
    if len(text) < 20:
        raise ExtractError("Не нашёл в файле текста.")
    return text
