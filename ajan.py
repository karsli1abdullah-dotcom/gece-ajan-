import datetime
import email.utils
import html
import json
import os
import re
import smtplib
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html.parser import HTMLParser

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "head"):
            self.skip = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "head"):
            self.skip = False

    def handle_data(self, data):
        if not self.skip:
            text = data.strip()
            if text:
                self.parts.append(text)

    def get_text(self):
        return " ".join(self.parts)


class ResmiGazeteParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_item = False
        self.item_depth = 0
        self.in_link = False
        self.current_href = ""
        self.current_text = []
        self.items = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        cls = attr_dict.get("class", "")
        if tag == "div" and "fihrist-item" in cls.split():
            self.in_item = True
            self.item_depth = 1
            return
        if self.in_item:
            if tag == "div":
                self.item_depth += 1
            if tag == "a" and not self.in_link:
                self.in_link = True
                self.current_href = attr_dict.get("href", "")
                self.current_text = []

    def handle_endtag(self, tag):
        if self.in_item:
            if tag == "a" and self.in_link:
                self.in_link = False
                title = " ".join("".join(self.current_text).split())
                title = re.sub(r"^[–—\-•\s]+", "", title).strip()
                if title and self.current_href:
                    self.items.append((title, self.current_href))
            if tag == "div":
                self.item_depth -= 1
                if self.item_depth <= 0:
                    self.in_item = False

    def handle_data(self, data):
        if self.in_item and self.in_link:
            self.current_text.append(data)


def log(msg):
    print(msg, flush=True)


def fetch_url(url, timeout=30, retries=2, headers=None):
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(2)
    raise last_err


def decode_bytes(raw_bytes, url=""):
    if "/eskiler/" in url:
        return raw_bytes.decode("windows-1254", errors="replace")
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return raw_bytes.decode("windows-1254", errors="replace")


def strip_html(text):
    if not text:
        return ""
    parser = TextExtractor()
    parser.feed(html.unescape(text))
    cleaned = parser.get_text()
    return re.sub(r"\s+", " ", cleaned).strip()


def truncate(text, limit=200):
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def read_lines_file(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]


def parse_rss_items(raw_xml, source_name, max_items):
    items = []
    root = ET.fromstring(raw_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    channel_items = root.findall(".//item")
    if channel_items:
        for node in channel_items[:max_items]:
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            pub_date = (node.findtext("pubDate") or "").strip()
            desc = strip_html(node.findtext("description") or "")
            if title and link:
                items.append({
                    "title": html.unescape(title),
                    "link": link,
                    "date": pub_date,
                    "source": source_name,
                    "description": truncate(desc, 200),
                })
        return items

    entries = root.findall(".//atom:entry", ns) or root.findall(".//entry")
    for node in entries[:max_items]:
        title = (node.findtext("atom:title", default="", namespaces=ns) or node.findtext("title") or "").strip()
        link = ""
        link_el = node.find("atom:link", ns)
        if link_el is not None:
            link = link_el.attrib.get("href", "").strip()
        if not link:
            link_el = node.find("link")
            if link_el is not None:
                link = (link_el.attrib.get("href") or link_el.text or "").strip()
        pub_date = (
            node.findtext("atom:updated", default="", namespaces=ns)
            or node.findtext("atom:published", default="", namespaces=ns)
            or node.findtext("updated")
            or node.findtext("published")
            or ""
        ).strip()
        desc = (
            node.findtext("atom:summary", default="", namespaces=ns)
            or node.findtext("atom:content", default="", namespaces=ns)
            or node.findtext("summary")
            or node.findtext("content")
            or ""
        )
        if title and link:
            items.append({
                "title": html.unescape(title),
                "link": link,
                "date": pub_date,
                "source": source_name,
                "description": truncate(strip_html(desc), 200),
            })
    return items


def fetch_resmi_gazete(today_str, date_display):
    url = f"https://www.resmigazete.gov.tr/fihrist?tarih={today_str}"
    raw = fetch_url(url, timeout=30, retries=2)
    content = decode_bytes(raw, url)
    parser = ResmiGazeteParser()
    parser.feed(content)
    results = []
    for title, href in parser.items:
        full_link = urllib.parse.urljoin("https://www.resmigazete.gov.tr", href)
        results.append({
            "title": title,
            "link": full_link,
            "date": date_display,
            "source": "Resmî Gazete",
            "description": "",
        })
    return results


def fetch_recent_issue_links(repo, token):
    if not repo or not token:
        return set()
    url = f"https://api.github.com/repos/{repo}/issues?state=all&per_page=7"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    raw = fetch_url(url, timeout=30, retries=2, headers=headers)
    issues = json.loads(raw.decode("utf-8"))
    links = set()
    for issue in issues:
        body = issue.get("body") or ""
        found = re.findall(r"https?://[^\s\)\]>\"']+", body)
        for link in found:
            links.add(link.rstrip(".,;"))
    return links


def call_gemini(prompt, api_key, primary_model, fallback_model):
    if not api_key:
        return None, None, "GEMINI_API_KEY tanımlı değil."

    def request_model(model_name):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        if not text.strip():
            raise ValueError("Gemini boş yanıt döndürdü.")
        return text

    errors = []
    for attempt in range(3):
        try:
            log(f"Gemini çağrısı yapılıyor ({primary_model}, deneme {attempt + 1}/3)...")
            return request_model(primary_model), primary_model, None
        except Exception as exc:
            errors.append(f"{primary_model} (deneme {attempt + 1}): {exc}")
            if attempt < 2:
                log("Gemini hata verdi, 20 saniye bekleniyor...")
                time.sleep(20)

    if fallback_model and fallback_model != primary_model:
        try:
            log(f"Yedek Gemini modeli deneniyor ({fallback_model})...")
            return request_model(fallback_model), fallback_model, None
        except Exception as exc:
            errors.append(f"{fallback_model}: {exc}")

    return None, None, " | ".join(errors)


def extract_json_array(text):
    start = text.find("[")
    if start == -1:
        return None
    depth = 0
    for idx in range(start, len(text)):
        ch = text[idx]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                candidate = text[start : idx + 1]
                return json.loads(candidate)
    return None


def fetch_article_text(url):
    try:
        raw = fetch_url(url, timeout=30, retries=2)
        decoded = decode_bytes(raw, url)
        text = strip_html(decoded)
        return text[:1500]
    except Exception:
        return ""


def markdown_to_simple_html(md_text):
    lines = md_text.splitlines()
    html_lines = []
    for line in lines:
        escaped = html.escape(line)
        escaped = re.sub(
            r"\[([^\]]+)\]\((https?://[^\)]+)\)",
            r'<a href="\2">\1</a>',
            escaped,
        )
        escaped = re.sub(r"\*([^\*]+)\*", r"<em>\1</em>", escaped)
        if escaped.startswith("### "):
            html_lines.append(f"<h3>{escaped[4:]}</h3>")
        elif escaped.startswith("## "):
            html_lines.append(f"<h2>{escaped[3:]}</h2>")
        elif escaped.startswith("- "):
            html_lines.append(f"<p style='margin:4px 0;'>&bull; {escaped[2:]}</p>")
        elif escaped.strip() == "":
            html_lines.append("<br>")
        else:
            html_lines.append(f"<p style='margin:6px 0;'>{escaped}</p>")
    return (
        "<html><body style='font-family:Arial,sans-serif;line-height:1.5;'>"
        + "\n".join(html_lines)
        + "</body></html>"
    )


def create_github_issue(repo, token, owner, title, body):
    if not repo or not token:
        log("GITHUB_REPOSITORY veya GITHUB_TOKEN eksik; issue açılamadı.")
        return None
    url = f"https://api.github.com/repos/{repo}/issues"
    payload_dict = {"title": title, "body": body}
    if owner:
        payload_dict["assignees"] = [owner]
    payload = json.dumps(payload_dict).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("html_url")


def send_email(subject, md_body, issue_url):
    gmail_address = os.environ.get("GMAIL_ADDRESS", "").strip()
    gmail_password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not gmail_address or not gmail_password:
        log("E-posta değişkenleri tanımlı değil; e-posta atlanıyor.")
        return

    full_md = md_body
    if issue_url:
        full_md += f"\n\n---\nGitHub Issue: [Bülteni GitHub'da aç]({issue_url})\n"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_address
    msg["To"] = gmail_address
    msg["Date"] = email.utils.formatdate(localtime=True)

    plain_part = MIMEText(full_md, "plain", "utf-8")
    html_part = MIMEText(markdown_to_simple_html(full_md), "html", "utf-8")
    msg.attach(plain_part)
    msg.attach(html_part)

    try:
        log("E-posta gönderiliyor...")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(gmail_address, gmail_password)
            server.sendmail(gmail_address, [gmail_address], msg.as_string())
        log("E-posta başarıyla gönderildi.")
    except Exception as exc:
        log(f"E-posta gönderilemedi: {exc}")


def format_source_status(status_lines):
    out = ["## Kaynak durumu"]
    for line in status_lines:
        out.append(f"- {line}")
    return "\n".join(out)


def main():
    tr_now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)
    today_iso = tr_now.strftime("%Y-%m-%d")
    today_display = tr_now.strftime("%d.%m.%Y")
    issue_title = f"Günlük bülten - {today_display}"

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    api_key = os.environ.get("GEMINI_API_KEY", "")
    primary_model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen")
    fallback_model = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")

    log("İlgi alanları okunuyor...")
    interests = read_lines_file("ilgi_alanlari.txt")
    if not interests:
        log("ilgi_alanlari.txt boş veya bulunamadı.")
        interests = ["genel eğitim haberleri"]
    log(f"{len(interests)} ilgi alanı okundu.")

    extra_feeds = read_lines_file("kaynaklar.txt")
    status_lines = []
    collected = []

    log("Resmî Gazete okunuyor...")
    try:
        rg_items = fetch_resmi_gazete(today_iso, today_display)
        collected.extend(rg_items)
        status_lines.append(f"Resmî Gazete ({today_iso}): {len(rg_items)} madde alındı")
        log(f"Resmî Gazete: {len(rg_items)} madde alındı.")
    except Exception as exc:
        status_lines.append(f"Resmî Gazete ({today_iso}): Hata - {exc}")
        log(f"Resmî Gazete hatası: {exc}")

    log("OGM duyuruları okunuyor...")
    ogm_url = "https://ogm.meb.gov.tr/meb_iys_dosyalar/xml/rss_duyurular.xml"
    try:
        raw_ogm = fetch_url(ogm_url, timeout=30, retries=2)
        ogm_items = parse_rss_items(raw_ogm, "OGM Duyuru", 15)
        collected.extend(ogm_items)
        status_lines.append(f"OGM RSS: {len(ogm_items)} madde alındı")
        log(f"OGM RSS: {len(ogm_items)} madde alındı.")
    except Exception as exc:
        status_lines.append(f"OGM RSS: Hata - {exc}")
        log(f"OGM RSS hatası: {exc}")

    for interest in interests:
        log(f"Google Haberler aranıyor: {interest}...")
        encoded = urllib.parse.quote_plus(interest)
        gn_url = f"https://news.google.com/rss/search?q={encoded}+when:1d&hl=tr&gl=TR&ceid=TR:tr"
        try:
            raw_gn = fetch_url(gn_url, timeout=30, retries=2)
            gn_items = parse_rss_items(raw_gn, f"Google Haberler ({interest})", 5)
            collected.extend(gn_items)
            status_lines.append(f"Google Haberler ({interest}): {len(gn_items)} madde alındı")
            log(f"Google Haberler ({interest}): {len(gn_items)} madde alındı.")
        except Exception as exc:
            status_lines.append(f"Google Haberler ({interest}): Hata - {exc}")
            log(f"Google Haberler ({interest}) hatası: {exc}")

    for feed_url in extra_feeds:
        log(f"Ek RSS okunuyor: {feed_url}...")
        try:
            raw_feed = fetch_url(feed_url, timeout=30, retries=2)
            domain = urllib.parse.urlparse(feed_url).netloc or feed_url
            feed_items = parse_rss_items(raw_feed, domain, 10)
            collected.extend(feed_items)
            status_lines.append(f"Ek RSS ({domain}): {len(feed_items)} madde alındı")
            log(f"Ek RSS ({domain}): {len(feed_items)} madde alındı.")
        except Exception as exc:
            status_lines.append(f"Ek RSS ({feed_url}): Hata - {exc}")
            log(f"Ek RSS hatası ({feed_url}): {exc}")

    log("Önceki issue bağlantıları kontrol ediliyor...")
    seen_links = set()
    try:
        seen_links = fetch_recent_issue_links(repo, token)
        log(f"Son 7 issue içinde {len(seen_links)} önceki bağlantı bulundu.")
    except Exception as exc:
        status_lines.append(f"Önceki issue kontrolü: Hata - {exc}")
        log(f"Önceki issue kontrol hatası: {exc}")

    unique_items = []
    batch_links = set()
    for item in collected:
        link = item["link"].strip().rstrip(".,;")
        if not link or link in seen_links or link in batch_links:
            continue
        batch_links.add(link)
        unique_items.append(item)

    if len(unique_items) > 60:
        unique_items = unique_items[:60]

    log(f"Tekilleştirme sonrası toplam {len(unique_items)} madde kaldı.")

    if not unique_items:
        body = (
            "Bugün kaynaklardan yeni madde bulunamadı.\n\n"
            + format_source_status(status_lines)
        )
        issue_url = create_github_issue(repo, token, owner, issue_title, body)
        send_email(issue_title, body, issue_url)
        log("İşlem tamamlandı (yeni madde yok).")
        return

    selection_list = []
    for idx, item in enumerate(unique_items, start=1):
        selection_list.append(
            f"{idx}. [{item['source']}] {item['title']} | Tarih: {item['date']} | Açıklama: {item['description']}"
        )

    selection_prompt = (
        "Sen bir günlük bülten editörüsün. Aşağıdaki ilgi alanlarına göre haber/duyuru listesinden "
        "en ilgili maddeleri seç.\n\n"
        "İlgi alanları:\n"
        + "\n".join(f"- {i}" for i in interests)
        + "\n\nKurallar:\n"
        "- Her ilgi alanı için en fazla 3 madde seç.\n"
        "- Toplamda en fazla 10 benzersiz madde seç.\n"
        "- Listede olmayan numara veya madde uydurma.\n"
        "- Cevabı YALNIZCA şu JSON biçiminde döndür, başka açıklama yazma:\n"
        '[{"ilgi_alani": "...", "maddeler": [1, 2]}]\n\n'
        "Liste:\n"
        + "\n".join(selection_list)
    )

    log("Gemini seçim yapıyor...")
    sel_text, used_sel_model, sel_err = call_gemini(
        selection_prompt, api_key, primary_model, fallback_model
    )

    parsed_selection = None
    if sel_text and not sel_err:
        try:
            parsed_selection = extract_json_array(sel_text)
        except Exception as exc:
            sel_err = f"JSON ayrıştırma hatası: {exc}"

    if not isinstance(parsed_selection, list):
        log(f"Gemini seçim aşaması başarısız: {sel_err}")
        plain_titles = "\n".join(
            f"- {it['title']} ({it['source']})" for it in unique_items[:20]
        )
        body = (
            f"**Hata:** {sel_err or 'Gemini geçerli bir seçim JSON yanıtı döndürmedi.'}\n\n"
            + format_source_status(status_lines)
            + "\n\n## Toplanan başlıklar (en fazla 20)\n"
            + plain_titles
        )
        issue_url = create_github_issue(repo, token, owner, "Gemini'ye ulaşılamadı", body)
        send_email("Gemini'ye ulaşılamadı", body, issue_url)
        return

    log(f"Gemini seçimi tamamlandı (Model: {used_sel_model}).")
    selected_indices = set()
    clean_groups = []
    for entry in parsed_selection:
        if not isinstance(entry, dict):
            continue
        area = str(entry.get("ilgi_alani", "")).strip()
        nums = entry.get("maddeler", [])
        valid_nums = []
        if isinstance(nums, list):
            for n in nums:
                if isinstance(n, int) and 1 <= n <= len(unique_items) and len(valid_nums) < 3:
                    valid_nums.append(n)
                    selected_indices.add(n)
        clean_groups.append({"ilgi_alani": area, "maddeler": valid_nums})

    if not selected_indices:
        log("Gemini hiçbir madde seçmedi; 2. çağrı yapılmıyor.")
        lines = []
        for area in interests:
            lines.append(f"### {area}\nBugün yeni bir şey yok.")
        body = (
            "\n\n".join(lines)
            + f"\n\n*Kullanılan model (seçim):* `{used_sel_model}`\n\n"
            + format_source_status(status_lines)
        )
        issue_url = create_github_issue(repo, token, owner, issue_title, body)
        send_email(issue_title, body, issue_url)
        return

    log("Seçilen maddelerin içerikleri getiriliyor...")
    selected_details = {}
    for idx in sorted(selected_indices):
        item = unique_items[idx - 1]
        log(f"İçerik okunuyor ({idx}): {item['title'][:50]}...")
        content_text = fetch_article_text(item["link"])
        selected_details[idx] = {
            "title": item["title"],
            "link": item["link"],
            "source": item["source"],
            "date": item["date"],
            "description": item["description"],
            "content": content_text,
        }

    log("Seçim çağrısı sonrası 5 saniye bekleniyor...")
    time.sleep(5)

    summary_payload = []
    for grp in clean_groups:
        grp_items = [selected_details[n] for n in grp["maddeler"] if n in selected_details]
        summary_payload.append({
            "ilgi_alani": grp["ilgi_alani"],
            "maddeler": grp_items,
        })

    summary_prompt = (
        "Aşağıdaki seçilmiş haber ve duyuruları kullanarak Türkçe, Markdown biçiminde bir günlük bülten yaz.\n\n"
        "Biçim kuralları:\n"
        "- Her ilgi alanı bir ara başlık olsun (### İlgi Alanı).\n"
        "- Her madde tam olarak şu biçimde yazılsın:\n"
        "  *[Başlık](bağlantı)* [Kaynak adı] · tarih\n"
        "  Altında 2-3 cümlelik Türkçe özet; son cümle 'bu neden benim için önemli' sorusuna cevap versin.\n"
        "- İçeriği olmayan ilgi alanı için altına yalnızca şunu yaz: Bugün yeni bir şey yok.\n\n"
        "Kesin kurallar:\n"
        "- Yalnızca verilen metinlere dayan, bilgi uydurma.\n"
        "- Başlıkları ve bağlantıları aynen koru.\n"
        "- Yabancı dildeki haberleri Türkçe özetle.\n\n"
        "Veri (JSON):\n"
        + json.dumps(summary_payload, ensure_ascii=False)
    )

    log("Gemini özet yazıyor...")
    summary_text, used_sum_model, sum_err = call_gemini(
        summary_prompt, api_key, primary_model, fallback_model
    )

    if not summary_text or sum_err:
        log(f"Gemini özet aşaması başarısız: {sum_err}")
        plain_titles = "\n".join(
            f"- {it['title']} ({it['source']})" for it in unique_items[:20]
        )
        body = (
            f"**Hata (özet aşaması):** {sum_err}\n\n"
            f"*Kullanılan model (seçim):* `{used_sel_model}`\n\n"
            + format_source_status(status_lines)
            + "\n\n## Toplanan başlıklar (en fazla 20)\n"
            + plain_titles
        )
        issue_url = create_github_issue(repo, token, owner, "Gemini'ye ulaşılamadı", body)
        send_email("Gemini'ye ulaşılamadı", body, issue_url)
        return

    log(f"Özet tamamlandı (Model: {used_sum_model}).")
    status_lines.append(f"Gemini modelleri: seçim=`{used_sel_model}`, özet=`{used_sum_model}`")
    final_body = summary_text.strip() + "\n\n" + format_source_status(status_lines)

    log("GitHub issue açılıyor...")
    issue_url = create_github_issue(repo, token, owner, issue_title, final_body)
    log(f"Issue açıldı: {issue_url}")

    send_email(issue_title, final_body, issue_url)
    log("Gece ajanı görevini tamamladı.")


if __name__ == "__main__":
    main()
