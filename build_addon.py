import html
import json
import os
import re
import urllib.parse
import urllib.request
from bs4 import BeautifulSoup

BLOG_FEED_URL = "https://www.classicofilm.com/feeds/posts/default"
OUTPUT_DIR = "addon"
PAGE_SIZE = 50  # Cambia a 100 si prefieres lotes de 100 películas


def fetch_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (ClasicoFilm-Stremio-Builder/1.5)"}
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_all_posts():
    posts = []
    start_index = 1
    max_results = 150

    while True:
        url = (
            f"{BLOG_FEED_URL}?alt=json"
            f"&start-index={start_index}&max-results={max_results}"
        )
        data = fetch_json(url)
        entries = data.get("feed", {}).get("entry", [])
        if not entries:
            break
        posts.extend(entries)
        if len(entries) < max_results:
            break
        start_index += max_results

    return posts


def strip_styles_and_scripts(raw_html):
    text = html.unescape(raw_html)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<iframe\b[^>]*>.*?</iframe>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<iframe\b[^>]*>", " ", text, flags=re.IGNORECASE)
    return text


def clean_synopsis_text(synopsis):
    synopsis = re.sub(
        r"""["']?\s*(?:width|height|frameborder|allow|allowfullscreen|scrolling|loading)\s*=\s*["']?[^"'>]+["']?""",
        " ",
        synopsis,
        flags=re.IGNORECASE,
    )
    synopsis = re.sub(r"\b(?:body|html)\s*,\s*(?:html|body)\s*\{.*$", "", synopsis, flags=re.IGNORECASE)
    synopsis = re.sub(r"\s+", " ", synopsis).strip(" \t\r\n\"'<>")
    return synopsis


def normalize_hf_url(url):
    url = html.unescape(urllib.parse.unquote(url)).strip().strip("'\"<>")
    url = re.sub(r"^https?://(?:www\.)?hf\.co/", "https://huggingface.co/", url, flags=re.IGNORECASE)
    url = url.replace("/blob/", "/resolve/")
    return url


def is_hf_mp4(url):
    low = url.lower()
    return ("huggingface.co/" in low) and (".mp4" in low)


def extract_hf_mp4_urls(raw_html):
    normalized_html = html.unescape(raw_html.replace("\\/", "/"))
    soup = BeautifulSoup(normalized_html, "html.parser")

    candidates = []

    for tag in soup.find_all(["source", "video"]):
        src = tag.get("src")
        if src:
            candidates.append(normalize_hf_url(src))

    for tag in soup.find_all("a"):
        href = tag.get("href")
        if href:
            candidates.append(normalize_hf_url(href))

    regex_matches = re.findall(
        r"https?://(?:www\.)?(?:huggingface\.co|hf\.co)/[^\s'\"<>\\]+\.mp4(?:\?[^\s'\"<>\\]*)?",
        urllib.parse.unquote(normalized_html),
        flags=re.IGNORECASE,
    )
    for m in regex_matches:
        candidates.append(normalize_hf_url(m))

    cleaned = []
    for u in candidates:
        if is_hf_mp4(u) and u not in cleaned:
            cleaned.append(u)
    return cleaned


def extract_resolution(title_text):
    match = re.search(
        r"\b(UHD-?\s*2160p|UHD-?\s*1080p|4K|FHD|HD-?\s*1080p|HD-?\s*720p|1080p|720p|2160p)\b",
        title_text,
        flags=re.IGNORECASE
    )
    return match.group(1).replace(" ", "").upper() if match else "MP4"


def extract_year(title_text, body_text):
    m_title = re.search(r"\((\d{4})\)", title_text)
    if m_title:
        return int(m_title.group(1))
    m_body = re.search(r"\bA[ñn]o\s+(\d{4})\b", body_text)
    if m_body:
        return int(m_body.group(1))
    return None


def clean_movie_title(title_text):
    t = re.sub(
        r"\b(UHD-?\s*2160p|UHD-?\s*1080p|4K|FHD|HD-?\s*1080p|HD-?\s*720p|1080p|720p|2160p)\b",
        "",
        title_text,
        flags=re.IGNORECASE
    )
    t = re.sub(r"\(\d{4}\)", "", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—|/·:")
    return t


def extract_poster(entry, raw_html):
    clean_html = strip_styles_and_scripts(raw_html)
    img_matches = re.findall(r"<img[^>]+src=['\"]([^'\"]+)['\"]", clean_html, flags=re.IGNORECASE)
    for src in img_matches:
        src_clean = html.unescape(src)
        if any(skip in src_clean.lower() for skip in ["resources.blogblog.com", "img1.blogblog.com", "spacer.gif", "icon"]):
            continue
        return src_clean

    thumb = entry.get("media$thumbnail", {})
    if isinstance(thumb, dict) and thumb.get("url"):
        return thumb["url"]
    return None


def extract_synopsis(plain_body):
    match = re.search(
        r"\bSinopsis\b\s*[:\-–—]?\s*(.+?)(?=\b(?:Premios|Cr[ií]ticas?|Reparto|Direcci[oó]n|Guion|M[uú]sica|Fotograf[ií]a|Productora|G[eé]nero|Ficha\s+t[eé]cnica|Ver\s+online|Descargar)\b|$)",
        plain_body,
        flags=re.IGNORECASE
    )
    if match:
        synopsis = clean_synopsis_text(match.group(1))
        if len(synopsis) > 25:
            return synopsis[:600]
    return None


def find_imdb_id(clean_title, year):
    if not clean_title:
        return None
    query = urllib.parse.quote(clean_title)
    url = f"https://v3-cinemeta.strem.io/catalog/movie/top/search={query}.json"
    try:
        data = fetch_json(url)
        metas = data.get("metas", [])
        if not metas:
            return None

        if year:
            for item in metas:
                item_year = str(item.get("year", ""))
                if str(year) in item_year:
                    imdb_id = item.get("id", "")
                    if imdb_id.startswith("tt"):
                        return imdb_id

        first_id = metas[0].get("id", "")
        return first_id if first_id.startswith("tt") else None
    except Exception:
        return None


def sanitize_manifest(manifest_data):
    resources = manifest_data.get("resources", [])
    cleaned_resources = []
    has_catalog = False

    for r in resources:
        if r == "catalog":
            has_catalog = True
            cleaned_resources.append(r)
        elif isinstance(r, dict):
            if r.get("name") == "catalog":
                has_catalog = True
            cleaned_resources.append(r)

    if not has_catalog:
        cleaned_resources.insert(0, "catalog")
    manifest_data["resources"] = cleaned_resources

    for cat in manifest_data.get("catalogs", []):
        if cat.get("id") == "clasicofilm-mp4":
            extras = cat.setdefault("extra", [])
            if not any(isinstance(e, dict) and e.get("name") == "skip" for e in extras):
                extras.append({"name": "skip", "isRequired": False})

    return manifest_data


def main():
    catalog_dir = os.path.join(OUTPUT_DIR, "catalog", "movie")
    stream_dir = os.path.join(OUTPUT_DIR, "stream", "movie")
    os.makedirs(catalog_dir, exist_ok=True)
    os.makedirs(stream_dir, exist_ok=True)

    posts = get_all_posts()
    print(f"Entradas obtenidas del feed: {len(posts)}")
    hf_hits = sum(
        1 for e in posts
        if "huggingface" in json.dumps(e, ensure_ascii=False).lower()
        or "hf.co" in json.dumps(e, ensure_ascii=False).lower()
    )
    mp4_hits = sum(1 for e in posts if ".mp4" in json.dumps(e, ensure_ascii=False).lower())
    print(f"[DIAG] Entradas con huggingface/hf.co: {hf_hits} | con .mp4: {mp4_hits}")

    metas = []
    streams_by_imdb = {}

    for entry in posts:
        raw_title = html.unescape(entry.get("title", {}).get("$t", "")).strip()
        raw_content = entry.get("content", {}).get("$t", "")
        if not raw_content:
            raw_content = entry.get("summary", {}).get("$t", "")
        clean_html = strip_styles_and_scripts(raw_content)
        plain_body = re.sub(r"<[^>]+>", " ", clean_html)
        plain_body = re.sub(r"\s+", " ", plain_body).strip()

        hf_urls = extract_hf_mp4_urls(raw_content)
        if not hf_urls:
            continue

        resolution = extract_resolution(raw_title)
        year = extract_year(raw_title, plain_body)
        clean_title = clean_movie_title(raw_title)
        imdb_id = find_imdb_id(clean_title, year)

        if not imdb_id:
            print(f"[AVISO] No se encontró IMDb ID para: '{raw_title}' (limpio: '{clean_title}', año: {year})")
            continue

        poster_url = extract_poster(entry, raw_content)
        synopsis = extract_synopsis(plain_body)

        if imdb_id not in streams_by_imdb:
            streams_by_imdb[imdb_id] = []
            meta_item = {
                "id": imdb_id,
                "type": "movie",
                "name": clean_title or raw_title
            }
            if year:
                meta_item["year"] = year
            if poster_url:
                meta_item["poster"] = poster_url
                meta_item["background"] = poster_url
            if synopsis:
                meta_item["description"] = synopsis
            metas.append(meta_item)

        for idx, mp4_url in enumerate(hf_urls, start=1):
            label = f"ClasicoFilm · {resolution} · MP4"
            if len(hf_urls) > 1:
                label += f" ({idx})"

            stream_obj = {
                "name": resolution,
                "title": label,
                "url": mp4_url
            }
            if stream_obj not in streams_by_imdb[imdb_id]:
                streams_by_imdb[imdb_id].append(stream_obj)

        print(f"[OK] Añadida: {clean_title} ({year}) [{resolution}] -> {imdb_id} ({len(hf_urls)} MP4)")

    if not metas:
        print("[AVISO] 0 películas detectadas. Se conserva el catálogo anterior para no vaciarlo.")
        return

    with open("manifest.json", "r", encoding="utf-8") as f:
        manifest_data = json.load(f)
    manifest_data = sanitize_manifest(manifest_data)
    with open(os.path.join(OUTPUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest_data, f, ensure_ascii=False, indent=2)

    for logo_name in ["logo.png", "logo.jpg", "logo.jpeg", "logo.webp"]:
        if os.path.exists(logo_name):
            with open(logo_name, "rb") as src_img, open(os.path.join(OUTPUT_DIR, logo_name), "wb") as dst_img:
                dst_img.write(src_img.read())

    catalog_path = os.path.join(catalog_dir, "classicofilm-mp4.json")
    with open(catalog_path, "w", encoding="utf-8") as f:
        json.dump({"metas": metas}, f, ensure_ascii=False, indent=2)

    for start in range(0, len(metas), PAGE_SIZE):
        chunk = metas[start:start + PAGE_SIZE]
        page_path = os.path.join(catalog_dir, f"classicofilm-mp4-skip={start}.json")
        with open(page_path, "w", encoding="utf-8") as f:
            json.dump({"metas": chunk}, f, ensure_ascii=False, indent=2)

    for imdb_id, stream_list in streams_by_imdb.items():
        stream_path = os.path.join(stream_dir, f"{imdb_id}.json")
        with open(stream_path, "w", encoding="utf-8") as f:
            json.dump({"streams": stream_list}, f, ensure_ascii=False, indent=2)

    print(f"\nProceso terminado. Total películas en Stremio: {len(metas)}")


if __name__ == "__main__":
    main()
