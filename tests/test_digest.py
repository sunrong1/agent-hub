from hub import digest

def _seed(conn):
    conn.execute("INSERT INTO ingest_items(source,url,title,fetched_at) VALUES('arxiv','http://x/1','Agent Paper A',strftime('%Y-%m-%dT%H:%M:%fZ','now'))")
    conn.commit()

async def test_digest_fallback_titles(conn):
    _seed(conn)
    text = await digest.build_digest(conn, summarizer=None)
    assert "Agent Paper A" in text and "摘要不可用" in text

async def test_digest_with_summary(conn):
    _seed(conn)
    async def fake_summarizer(listing):
        return "本周要点：Agent评测"
    text = await digest.build_digest(conn, summarizer=fake_summarizer)
    assert "本周要点" in text and "Agent Paper A" in text

async def test_digest_empty(conn):
    text = await digest.build_digest(conn)
    assert "无新条目" in text
