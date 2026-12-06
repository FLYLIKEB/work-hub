"""로컬 전문검색: python3 -m hub.search 결제 토스"""
import sys

from .common import connect


def search(conn, q, limit=20):
    if len(q) >= 3:  # trigram 토크나이저는 3글자 이상만 MATCH 가능
        return conn.execute(
            "SELECT i.* FROM items_fts f JOIN items i ON i.rowid = f.rowid "
            "WHERE items_fts MATCH ? ORDER BY rank LIMIT ?", ('"' + q.replace('"', '""') + '"', limit)
        ).fetchall()
    like = f"%{q}%"
    return conn.execute(
        "SELECT * FROM items WHERE title LIKE ? OR body LIKE ? ORDER BY updated_at DESC LIMIT ?",
        (like, like, limit),
    ).fetchall()


if __name__ == "__main__":
    for r in search(connect(), " ".join(sys.argv[1:])):
        text = " ".join(x for x in (r["title"], r["body"]) if x).replace("\n", " ")[:100]
        print(f"{(r['updated_at'] or '')[:10]} [{r['source']} {r['container'] or ''}] {text}\n    {r['url']}")
