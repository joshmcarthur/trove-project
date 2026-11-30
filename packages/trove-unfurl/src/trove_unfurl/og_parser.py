from html.parser import HTMLParser


class OgParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.og_title = None
        self.twitter_title = None
        self.title = None
        self.og_image = None
        self.twitter_image = None
        self._in_title = False
        self._title_chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): value for key, value in attrs}
        if tag == "title":
            self._in_title = True
            return
        if tag != "meta":
            return
        prop = (attrs.get("property") or attrs.get("name") or "").lower()
        content = (attrs.get("content") or "").strip()
        if not content:
            return
        if prop == "og:title":
            self.og_title = content
        elif prop == "twitter:title":
            self.twitter_title = content
        elif prop in {"og:image", "og:image:url"} and self.og_image is None:
            self.og_image = content
        elif prop == "twitter:image" and self.twitter_image is None:
            self.twitter_image = content

    def handle_endtag(self, tag):
        if tag != "title" or not self._in_title:
            return
        self._in_title = False
        text = "".join(self._title_chunks).strip()
        if text and self.title is None:
            self.title = text

    def handle_data(self, data):
        if self._in_title:
            self._title_chunks.append(data)
