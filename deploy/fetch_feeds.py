#!/usr/bin/env python3
"""ai 机情报抓取：RSS → dev /ingest，失败落 spool 下轮补推。stdlib only。"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feeds import parse_rss

SOURCES = [("arxiv_cs_ai", "https://export.arxiv.org/rss/cs.AI"),
           ("arxiv_cs_cl", "https://export.arxiv.org/rss/cs.CL"),
           ("hf_blog", "https://huggingface.co/blog/feed.xml")]
HUB = os.environ["HUB_URL"].rstrip("/")
TOKEN = os.environ["HUB_INTERNAL_TOKEN"]
SPOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spool.jsonl")


def post(item):
    req = urllib.request.Request(
        HUB + "/api/v1/ingest", data=json.dumps(item).encode(),
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def main():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if os.path.exists(SPOOL):
        keep = []
        for line in open(SPOOL):
            try:
                post(json.loads(line))
            except Exception:
                keep.append(line)
        open(SPOOL, "w").writelines(keep)
    sent = failed = 0
    for source, url in SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hub-fetcher/1.0"})
            xml_text = urllib.request.urlopen(req, timeout=25).read().decode(errors="replace")
            items = parse_rss(xml_text, source)[:15]
        except Exception as e:
            print(source, "fetch-fail", e)
            continue
        for it in items:
            it["fetched_at"] = now
            try:
                post(it)
                sent += 1
            except Exception:
                with open(SPOOL, "a") as f:
                    f.write(json.dumps(it, ensure_ascii=False) + "\n")
                failed += 1
    print(f"sent={sent} spooled={failed}")


if __name__ == "__main__":
    main()
