"""RSS 解析（RSS2.0 与 RDF/RSS1.0 通吃），stdlib only，ai 机 fetcher 复用本文件。"""
import xml.etree.ElementTree as ET


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_rss(xml_text, source):
    root = ET.fromstring(xml_text)
    items = []
    for el in root.iter():
        if _local(el.tag) != "item":
            continue
        title = link = None
        for ch in el:
            n = _local(ch.tag)
            if n == "title":
                title = (ch.text or "").strip()
            elif n == "link":
                link = (ch.text or "").strip()
        if title and link:
            items.append({"title": title, "url": link, "source": source})
    return items
