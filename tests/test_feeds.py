from hub.feeds import parse_rss

RSS2 = '''<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Agent Paper A</title><link>http://arxiv.org/abs/1</link></item>
<item><title>Agent Paper B</title><link>http://arxiv.org/abs/2</link></item>
</channel></rss>'''

RDF = '''<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/">
<item rdf:about="http://arxiv.org/abs/3"><title>RDF Paper</title><link>http://arxiv.org/abs/3</link></item>
</rdf:RDF>'''

def test_parse_rss2():
    items = parse_rss(RSS2, "arxiv")
    assert len(items) == 2 and items[0]["title"] == "Agent Paper A"
    assert items[0]["url"] == "http://arxiv.org/abs/1" and items[0]["source"] == "arxiv"

def test_parse_rdf():
    items = parse_rss(RDF, "arxiv")
    assert len(items) == 1 and items[0]["title"] == "RDF Paper"
