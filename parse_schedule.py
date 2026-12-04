import datetime
import io
import json
import os
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from PIL import Image
import pytesseract
import requests

PAGE_URL = "https://kmtko.my1.ru/index/raspisanie_zanjatij_ochno/0-403"
GROUP_TARGET = "25-СА-1"
OUT_FILE = "schedule_25_ca_1.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
}


def load_existing_json(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "group": GROUP_TARGET,
        "updated_at": "",
        "image_url": "",
        "lessons": []
    }


def get_corpus_a_image_url() -> str | None:
    resp = requests.get(PAGE_URL, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    html = resp.text
    lower = html.lower()

    markers = [
        "расписание корпус а",
        'корпус "а"',
        "корпус «а»",
        "корпус „а“",
        "корпус а",
    ]
    start_pos = -1
    for m in markers:
        idx = lower.find(m)
        if idx != -1:
            start_pos = idx
            break

    scope = html[start_pos:] if start_pos != -1 else html
    soup = BeautifulSoup(scope, "html.parser")

    for img in soup.find_all("img"):
        src = (img.get("src") or "").strip()
        if not src:
            continue
        full_url = urljoin(PAGE_URL, src)
        bad_tokens = ["/.s/", "counter", "logo", "icon", "banner"]
        if any(tok in full_url.lower() for tok in bad_tokens):
            continue
        return full_url
    return None


def is_target_group(text: str) -> bool:
    norm = re.sub(r"\s+", "", text)
    return bool(re.search(r"(?:^|[^0-9])25[-–—.]?[сc][аa][-–—.]?[1il|](?![0-9])", norm, re.IGNORECASE))


def is_other_group(text: str) -> bool:
    if is_target_group(text):
        return False
    return bool(re.search(r"(?:^|[\s(])\d{2}[\s.\-–—]*[0-9а-яa-z]{1,6}[\s.\-–—]*\d+(?:$|[\s).,])", text, re.IGNORECASE))


def normalize_typos(text: str) -> str:
    replacements = [
        (r"каозо", "Каб.305"),
        (r"као\.?\s*о", "Каб.106"),
        (r"дорисова", "Борисова"),
        (r"коточигова", "Коточигова"),
        (r"(^|[\s(])A\.?\s*L\.?(?=[\s.,)]|$)", r"\1А.Е."),
        (r"(^|[\s(])м\.?\s*и\.?(?=[\s.,)]|$)", r"\1М.И."),
        (r"(^|[\s•(])каб\.?\s*(\d+)", r"\1Каб.\2"),
    ]
    out = text
    for pat, rep in replacements:
        out = re.sub(pat, rep, out, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", out).strip()


def extract_lessons_from_image(img: Image.Image) -> list[str]:
    w, h = img.size
    # Увеличиваем картинку для более точного распознавания мелкого шрифта таблицы
    up = img.resize((int(w * 2.0), int(h * 2.0)), Image.Resampling.LANCZOS)

    data = pytesseract.image_to_data(
        up,
        lang="rus+eng",
        config="--psm 6",
        output_type=pytesseract.Output.DICT,
    )

    words = []
    n = len(data["text"])
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        words.append({
            "text": txt,
            "left": data["left"][i],
            "top": data["top"][i],
            "width": data["width"][i],
            "height": data["height"][i],
        })

    # Ищем слово/фрагмент группы 25-СА-1
    target_box = None
    for idx, item in enumerate(words):
        if is_target_group(item["text"]):
            target_box = item
            break
        if idx + 2 < n:
            combo = f"{words[idx]['text']}{words[idx+1]['text']}{words[idx+2]['text']}"
            if is_target_group(combo):
                target_box = item
                break

    if not target_box:
        return []

    row_center_y = target_box["top"] + target_box["height"] / 2
    row_h = max(target_box["height"] * 2.2, up.height * 0.032)
    y_min = row_center_y - row_h * 0.55
    y_max = row_center_y + row_h * 0.55

    # Берём слова только в вертикальных пределах найденной строки и правее столбца групп
    row_words = [
        item for item in words
        if y_min <= (item["top"] + item["height"] / 2) <= y_max
        and item["left"] > up.width * 0.10
    ]
    if not row_words:
        return []

    # Делим ширину таблицы (после левого столбца ~0.11..0.95) на 4 столбца пар
    x_start = up.width * 0.11
    x_end = up.width * 0.95
    col_w = (x_end - x_start) / 4.0

    lessons = []
    for p in range(4):
        c_left = x_start + p * col_w - col_w * 0.04
        c_right = x_start + (p + 1) * col_w + col_w * 0.04
        cell_items = [
            item for item in row_words
            if c_left <= (item["left"] + item["width"] / 2) <= c_right
        ]
        if not cell_items:
            continue

        # Сортируем сверху вниз, затем слева направо
        cell_items.sort(key=lambda it: (round(it["top"] / 12), it["left"]))
        raw_cell = " ".join(it["text"] for it in cell_items)
        cleaned = normalize_typos(raw_cell)
        cleaned = re.sub(r"^[-–—•.,\s]+|[-–—•.,\s]+$", "", cleaned).strip()

        if len(cleaned) >= 2 and not is_other_group(cleaned):
            lessons.append(f"{p + 1} пара • {cleaned}")

    return lessons


def main():
    existing = load_existing_json(OUT_FILE)
    img_url = get_corpus_a_image_url()
    if not img_url:
        print("Image URL not found")
        return

    img_resp = requests.get(img_url, headers=HEADERS, timeout=20)
    img_resp.raise_for_status()
    img = Image.open(io.BytesIO(img_resp.content)).convert("RGB")

    lessons = extract_lessons_from_image(img)
    now_str = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).strftime("%H:%M")

    payload = {
        "group": GROUP_TARGET,
        "image_url": img_url,
        "updated_at": now_str if lessons else existing.get("updated_at", now_str),
        "lessons": lessons if lessons else existing.get("lessons", []),
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print("Saved:", json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
