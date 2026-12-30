import html
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

HOSTS = {"github.blog", "blog.github.com"}
ARTICLE_PATH = re.compile(r"/changelog/\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*/?")
URLS = re.compile(r"https://[^\s<>()\"']+", re.IGNORECASE)
MAX_BYTES = 1024 * 1024
MAX_TEXT = 30000


def article_id(url):
    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme.lower() != "https" or parts.netloc.lower() not in HOSTS
                or not ARTICLE_PATH.fullmatch(parts.path)):
            return None
        return parts.path.rstrip("/")
    except ValueError:
        return None


def article_ids(text):
    return {identity for match in URLS.findall(text or "")
            if (identity := article_id(match.rstrip(".,;:!?")))}


def incomplete(text):
    return not text or bool(re.search(
        r"(?:\.\.\.|…)\s*$|\b(?:continue reading|read more)\b", text, re.IGNORECASE
    ))


class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.skip = 0
        self.parts = []
        self.finished = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if not self.depth and (tag == "article" or "entry-content" in classes):
            self.depth = 1
        elif self.depth:
            if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
                self.depth += 1
            if tag in {"script", "style", "nav", "footer", "aside"}:
                self.skip += 1

    def handle_endtag(self, tag):
        if self.depth and tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            if tag in {"script", "style", "nav", "footer", "aside"} and self.skip:
                self.skip -= 1
            self.depth -= 1
            if not self.depth:
                self.finished = True

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.parts.append(data)


class ArticleRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, identity):
        self.identity = identity
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        if self.count > 3 or article_id(newurl) != self.identity:
            raise ValueError("unsafe or excessive article redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class FeedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        parts = urllib.parse.urlsplit(newurl)
        if (self.count > 3 or parts.scheme.lower() != "https"
                or parts.netloc.lower() not in HOSTS
                or parts.path.rstrip("/") != "/changelog/feed"):
            raise ValueError("unsafe or excessive feed redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_feed(page):
    url = "https://github.blog/changelog/feed/"
    if page > 1:
        url += f"?paged={page}"
    request = urllib.request.Request(url, headers={"User-Agent": "GitHub-Changelog-Bot/1.0"})
    with urllib.request.build_opener(FeedRedirects()).open(request, timeout=30) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("feed exceeds byte limit")
    return raw


def fetch_article(url):
    identity = article_id(url)
    if not identity:
        raise ValueError("invalid changelog article URL")
    opener = urllib.request.build_opener(ArticleRedirects(identity))
    request = urllib.request.Request(url, headers={"User-Agent": "GitHub-Changelog-Bot/1.0"})
    with opener.open(request, timeout=5) as response:
        if article_id(response.geturl()) != identity:
            raise ValueError("unsafe article destination")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("article exceeds byte limit")
    parser = ArticleParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
    if not parser.finished or incomplete(text) or len(text) > MAX_TEXT:
        raise ValueError("article text missing or incomplete")
    return text


def rss_evidence(item, url, allow_fetch=True):
    full = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", full)).strip())
    if text and len(text) <= MAX_TEXT and not incomplete(text):
        return text, "rss_full", True
    try:
        if allow_fetch:
            return fetch_article(url), "article", True
    except (OSError, ValueError, urllib.error.URLError):
        pass
    description = item.findtext("description") or ""
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", description)).strip())
    return text[:MAX_TEXT], "rss_excerpt", False
