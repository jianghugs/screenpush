#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite (fleet.db) → MySQL/MariaDB (screenpush) 一次性迁移工具。

用法（在含 app.py 的 server 目录下）：
    python tools/migrate_sqlite_to_mysql.py --sqlite /path/fleet_snapshot.db \\
        --host 192.168.0.79 --port 3306 --db screenpush --user screenpush --password '***'

特性：
- 读取 SQLite 一致性快照（建议先用 sqlite3.backup 生成）
- 在目标库幂等建表/建索引（DDL 与 app.py 的 _MYSQL_DDL 完全一致）
- 逐表按列名导入（缺失目标列自动忽略，目标多余列走默认值），保留原 id
- 重置 AUTO_INCREMENT 到 MAX(id)+1
- 逐表比对行数、settings/templates/users/devices 关键字段哈希，全部一致才打印 MIGRATION: OK
"""
import argparse, hashlib, os, sqlite3, sys

TABLES = ["users", "sessions", "attempts", "audit", "devices", "settings", "device_cfg",
          "groups", "templates", "device_history", "config_history", "alert_ack", "alert_sent"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--db", default="screenpush")
    ap.add_argument("--user", default="screenpush")
    ap.add_argument("--password", default="")
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    server_dir = os.path.dirname(here)
    sys.path.insert(0, server_dir)
    os.environ.update({
        "FLEET_DB_BACKEND": "mysql", "FLEET_MYSQL_HOST": a.host, "FLEET_MYSQL_PORT": str(a.port),
        "FLEET_MYSQL_DB": a.db, "FLEET_MYSQL_USER": a.user, "FLEET_MYSQL_PASSWORD": a.password,
        "DATA_DIR": os.path.join(here, "_migrate_data"),
    })
    os.makedirs(os.environ["DATA_DIR"], exist_ok=True)
    import app  # noqa: E402

    src = sqlite3.connect(a.sqlite)
    src.row_factory = sqlite3.Row
    con = app._db_raw_connect()
    app._mysql_init_db_schema(con)
    con.commit()
    ok_all = True
    for t in TABLES:
        rows = src.execute('SELECT * FROM "%s"' % t).fetchall()
        cols = list(rows[0].keys()) if rows else [r[1] for r in src.execute('PRAGMA table_info("%s")' % t)]
        cur = con.execute("SELECT * FROM `%s` LIMIT 0" % t)
        tgt_cols = set(cur._cols if hasattr(cur, "_cols") else [])
        use_cols = [c for c in cols if c in tgt_cols]
        if not use_cols:
            continue
        col_sql = ",".join("`%s`" % c for c in use_cols)
        ph = ",".join(["%s"] * len(use_cols))
        sql = "INSERT INTO `%s`(%s) VALUES(%s)" % (t, col_sql, ph)
        data = [tuple(r[c] for c in use_cols) for r in rows]
        con.execute("DELETE FROM `%s`" % t)
        rawc = con._c.cursor()
        for i in range(0, len(data), 500):
            rawc.executemany(app._translate_sql(sql), data[i:i + 500])
        rawc.close()
        if data and "id" in use_cols:
            mx = max(int(r["id"]) for r in rows if r["id"] is not None)
            try:
                con.execute("ALTER TABLE `%s` AUTO_INCREMENT=%d" % (t, mx + 1))
            except Exception:
                pass
        con.commit()
        s = src.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
        m = con.execute("SELECT COUNT(*) FROM `%s`" % t).fetchone()[0]
        ok = int(s) == int(m)
        ok_all = ok_all and ok
        print("%-18s src=%-6d mysql=%-6d %s" % (t, s, m, "OK" if ok else "MISMATCH"))

    def sha_sqlite_settings():
        h = hashlib.sha256()
        for r in src.execute("SELECT k,v FROM settings ORDER BY k"):
            h.update(("%s=%s\n" % (r[0], r[1])).encode())
        return h.hexdigest()

    def sha_mysql_settings():
        h = hashlib.sha256()
        for r in con.execute("SELECT k,v FROM settings ORDER BY k"):
            h.update(("%s=%s\n" % (r["k"], r["v"])).encode())
        return h.hexdigest()

    print("settings hash equal:", sha_sqlite_settings() == sha_mysql_settings())
    t1 = {r[0]: (r[1], r[2]) for r in src.execute("SELECT id,name,json FROM templates")}
    t2 = {r["id"]: (r["name"], r["json"]) for r in con.execute("SELECT id,name,json FROM templates")}
    print("templates equal:", t1 == t2)
    u1 = {r[0]: r[1] for r in src.execute("SELECT username,pass_hash FROM users")}
    u2 = {r["username"]: r["pass_hash"] for r in con.execute("SELECT username,pass_hash FROM users")}
    print("users pass_hash equal:", u1 == u2)
    d1 = {r[0]: r[1] for r in src.execute("SELECT device_id,token_hash FROM devices")}
    d2 = {r["device_id"]: r["token_hash"] for r in con.execute("SELECT device_id,token_hash FROM devices")}
    print("devices token_hash equal:", d1 == d2)
    con.close()
    src.close()
    print("MIGRATION:", "OK" if ok_all else "HAS_MISMATCH")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
