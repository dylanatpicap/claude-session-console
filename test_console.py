"""Server-side guards: session scope, browse roots (symlinks, credentials files), session ids and auth.
Run: <venv python> test_console.py   (prints "ok")"""
import importlib
import os
import tempfile

tmp = tempfile.mkdtemp()
root = os.path.join(tmp, "root")
outside = os.path.join(tmp, "outside")
os.makedirs(os.path.join(root, "repo"))
os.makedirs(outside)
for p, body in [(os.path.join(root, "repo", "a.py"), "x"), (os.path.join(root, "repo", ".env"), "SECRET=1"),
                (os.path.join(root, "repo", ".env.example"), "SECRET="), (os.path.join(outside, "s.txt"), "s")]:
    open(p, "w").write(body)
os.symlink(outside, os.path.join(root, "repo", "link_out"))

os.environ["SESSION_CONSOLE_ONLY"] = "/home/u/share_folder/duy"
os.environ["SESSION_CONSOLE_ROOTS"] = root
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")  # throwaway index.db
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(tmp, "claude")  # throwaway ~/.claude/projects
proj = os.path.join(tmp, "claude", "projects", "-home-u-share-folder-duy-repo")
os.makedirs(proj)
SID_OK, SID_BAD = "11111111-1111-1111-1111-111111111111", "00000000-0000-0000-0000-000000000000"
with open(os.path.join(proj, SID_OK + ".jsonl"), "w") as f:
    f.write("[1, 2]\n")  # valid JSON that is not a record
    for i in range(4):
        f.write('{"type": "user", "timestamp": "2026-11-27T00:00:0%dZ", "message": {"role": "user", "content": "q%d"}}\n' % (i, i))
open(os.path.join(proj, SID_BAD + ".jsonl"), "w").write('{"type": "user"}\n')
os.chmod(os.path.join(proj, SID_BAD + ".jsonl"), 0)  # unreadable
srv = importlib.import_module("session_console.server")

# scope: the dir, its subdirs and scratchpads named after them; nothing else
assert srv.in_scope("/home/u/share_folder/duy")
assert srv.in_scope("/home/u/share_folder/duy/market_features")
assert srv.in_scope("-home-u-share-folder-duy-market-features")  # project folder name
assert srv.in_scope("-tmp-claude-1001--home-u-share-folder-duy-market-features-abc-scratchpad")
assert not srv.in_scope("/home/u/share_folder/vpa/backtest")
assert not srv.in_scope("-home-u-nhat-execution")
assert not srv.in_scope("/home/u")
assert not srv.in_scope("")


def refused(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return True
    return False


# browse roots: symlinks resolved, credentials refused, examples allowed
assert srv.resolve_under_root(root, "repo/a.py")[1].endswith("repo/a.py")
assert refused(srv.resolve_under_root, root, "repo/link_out/s.txt")  # symlink leading outside the root
assert refused(srv.resolve_under_root, root, "../outside/s.txt")
assert refused(srv.resolve_under_root, root, "repo/.env")
assert not refused(srv.resolve_under_root, root, "repo/.env.example")
assert refused(srv.read_file_preview, root, "repo/.env")
assert refused(srv.check_browse_root, outside)
assert refused(srv.check_browse_root, os.path.join(root, "repo", "link_out"))
assert all(d["path"].startswith(root) or root.startswith(d["path"]) for d in srv.list_subdirs(tmp + "/")["dirs"])

# session ids never reach glob / argv unless they are UUIDs
for bad in ("*", "--help", "../x", ""):
    assert srv.transcript_path(bad) is None


# auth: POST takes the header only; GET also takes ?token= and the cookie
class H(srv.Handler):
    def __init__(self, headers):
        self.headers = headers


srv.TOKEN = "t0k"
assert H({"Authorization": "Bearer t0k"})._authed({})
assert not H({"Authorization": "Bearer nope"})._authed({}, get=True)
assert not H({})._authed({"token": ["t0k"]})  # POST with the token in the URL
assert H({})._authed({"token": ["t0k"]}, get=True)
assert not H({"Cookie": "sc_token=t0k"})._authed({})  # POST with the cookie
assert H({"Cookie": "a=1; sc_token=t0k"})._authed({}, get=True)
assert not H({"Cookie": "sc_token=bad"})._authed({}, get=True)
assert not H({})._authed({}, get=True)

# a negative Content-Length must not mean "read until the client hangs up"
try:
    H({"Content-Length": "-1"})._body()
    raise AssertionError("negative Content-Length accepted")
except ValueError:
    pass

# a card that failed is retried after an hour even when its session never grows again
import time
c = srv.index_db()
now = time.time()
for sid, ts in (("old-fail", now - 7200), ("new-fail", now - 60)):
    c.execute("INSERT INTO files(sid, path, offset, size, mtime, n) VALUES (?,?,0,0,?,10)", (sid, "/x", now - 9000))
    c.execute("INSERT INTO cards(sid, n_at, card, ts, model, err) VALUES (?,10,NULL,?,'haiku','rate limited')", (sid, ts))
c.commit()
pending = srv.cards_pending(c, limit=10)
assert "old-fail" in pending and "new-fail" not in pending, pending

# caches keyed by client-supplied paths stay bounded
d = {}
for i in range(100):
    srv.cache_put(d, i, i, cap=10)
assert len(d) == 10 and 99 in d and 0 not in d

# an unreadable transcript is reported and skipped; the others still get indexed (non-record lines ignored)
st = srv.refresh_index(force=True)
n_ok = c.execute("SELECT n FROM files WHERE sid=?", (SID_OK,)).fetchone()
assert n_ok and n_ok[0] == 4, n_ok
assert any(e.startswith(SID_BAD[:8]) for e in st["file_errs"]), st

# ?now=1 while the background writer holds the lock: answers after a short wait, without a second haiku call
srv.write_card = lambda sid, timeout=120: (_ for _ in ()).throw(AssertionError("haiku called"))
srv.CARD_LOCK.acquire()
t0 = time.time()
r = srv.wiki_card(SID_OK, now=True)
srv.CARD_LOCK.release()
assert time.time() - t0 < 8 and "busy" in (r["card_err"] or ""), r
os.chmod(os.path.join(proj, SID_BAD + ".jsonl"), 0o600)

# a session that ran `cd /tmp` mid-way: it still belongs to its launch dir, is still seen as alive (not "resume"),
# and a Send must never kill its tmux pane to restart it
import json
SID_CD = "22222222-2222-2222-2222-222222222222"
with open(os.path.join(proj, SID_CD + ".jsonl"), "w") as f:
    f.write(json.dumps({"type": "attachment", "cwd": "/home/u/share_folder/duy/repo"}) + "\n")
    f.write(json.dumps({"type": "user", "cwd": "/tmp/claude-1/-home-u-share-folder-duy-repo/x/scratchpad", "message": {"content": "hi"}}) + "\n")
    f.write(json.dumps({"type": "assistant", "cwd": "/tmp", "message": {"content": "ok"}}) + "\n")
assert srv.transcript_meta(srv.transcript_path(SID_CD))["cwd"] == "/home/u/share_folder/duy/repo"
wiki = importlib.import_module("session_console.wiki")
assert wiki.meta_of(srv.transcript_path(SID_CD))["cwd"] == "/home/u/share_folder/duy/repo"
os.makedirs(srv.SESS_REG, exist_ok=True)
json.dump({"sessionId": SID_CD, "pid": os.getpid(), "cwd": "/tmp", "kind": "interactive", "tmux": "cc-22222222:0.0"},
          open(os.path.join(srv.SESS_REG, "cd.json"), "w"))
live = srv.Handler._running_item(None, SID_CD)
assert live and live["pid"] == os.getpid(), live
assert srv.Handler._control_for(type("H", (), {"_running_item": srv.Handler._running_item})(), SID_CD)[0] == "tmux"
if srv.tmux_available():
    try:
        srv.start_in_tmux(SID_CD, root)
        raise AssertionError("start_in_tmux restarted a live session")
    except ValueError as e:
        assert "still running" in str(e), e

# effort: only the CLI's levels reach argv / the terminal
assert srv.effort_of({"effort": "xhigh"}) == "xhigh" and srv.effort_of({}) is None
assert refused(srv.effort_of, {"effort": "high; rm -rf ~"})

# usage: the `limits` shape wins; the old five_hour / seven_day keys only when it is missing
rows = srv.usage_rows({"limits": [{"group": "weekly", "percent": 21, "resets_at": "x", "scope": None},
                                  {"group": "weekly", "percent": 22, "scope": {"model": {"display_name": "Fable"}}}],
                       "seven_day": {"utilization": 99}})
assert [(r["label"], r["percent"]) for r in rows] == [("7 ngày · mọi model", 21), ("7 ngày · Fable", 22)], rows
assert [r["model"] for r in rows] == [None, "Fable"], rows
assert [r["percent"] for r in srv.usage_rows({"five_hour": {"utilization": 40.4}, "seven_day": None})] == [40]

# usage fetch: only on force or once the last try is an hour old, and a failed try (429) is not retried by page loads
import io, urllib.error, urllib.request
json.dump({"claudeAiOauth": {"accessToken": "t"}}, open(os.path.join(srv.CLAUDE_DIR, ".credentials.json"), "w"))
calls, fail = [], [False]
def fake_urlopen(req, timeout=None):
    calls.append(req.full_url)
    if fail[0]:
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    return io.BytesIO(json.dumps({"limits": [{"group": "weekly", "percent": 30}]}).encode())
real_urlopen, urllib.request.urlopen = urllib.request.urlopen, fake_urlopen
srv.USAGE.update(at=0, body=None)
assert srv.claude_usage()["rows"][0]["percent"] == 30 and len(calls) == 1
srv.claude_usage(); assert len(calls) == 1  # page load within the hour: cached
fail[0] = True
b = srv.claude_usage(force=True); assert len(calls) == 2 and "429" in b["error"] and b["rows"][0]["percent"] == 30
srv.claude_usage(); assert len(calls) == 2  # rate limited: no retry until forced or an hour later
srv.USAGE["at"] -= 3601; fail[0] = False
assert "error" not in srv.claude_usage() and len(calls) == 3
urllib.request.urlopen = real_urlopen

# machine: sane RAM / CPU numbers on Linux, nothing elsewhere; a second call reuses the first sample (no sleep)
m = srv.machine_stats()
if os.path.exists("/proc/meminfo"):
    assert 0 < m["mem_avail"] <= m["mem_total"] and 0 <= m["cpu"] <= 100 and m["cpus"] >= 1, m
    time.sleep(0.05)  # past the next clock tick; two calls inside one tick resample on purpose
    t = time.time(); srv.machine_stats(); assert time.time() - t < 0.2
else:
    assert m == {}
# a long message (past tmux's ~16KB send-keys cap) still reaches the pane byte for byte
if srv.tmux_available():
    import subprocess
    out = os.path.join(tmp, "pane.out")
    subprocess.run(["tmux", "new-session", "-d", "-s", "sc-test-long", f"cat > {out}"], check=True)
    try:
        big = ("dòng 🎄 " * 50 + "\n") * 100
        srv.tmux_send("sc-test-long", big)
        time.sleep(0.5); subprocess.run(["tmux", "send-keys", "-t", "sc-test-long", "C-d"]); time.sleep(0.5)
        assert open(out).read().rstrip("\n") == big.rstrip("\n")
    finally:
        subprocess.run(["tmux", "kill-session", "-t", "sc-test-long"], stderr=subprocess.DEVNULL)
# pending tasks: no title -> dropped, unknown status -> first, non-http link dropped, ids kept, round trip through the file
srv.TASKS_PATH = os.path.join(tmp, "tasks.json")
got = srv.save_tasks([{"title": "a", "status": "Xong", "link": "https://x/1", "id": "k1"}, {"title": "  "},
                      {"title": "b", "status": "??", "link": "javascript:alert(1)"}, "junk"])
assert [(t["title"], t["status"], t["link"]) for t in got] == [("a", "Xong", "https://x/1"), ("b", "Chờ bồ", "")]
assert got[0]["id"] == "k1" and got[1]["id"] and srv.load_tasks() == got
# a task's session: a pasted session:// link keeps the id; anything else is dropped
got = srv.save_tasks([{"title": "a", "sid": "session://" + SID_OK + "?ts=2026-11-27T00:00:01Z"}, {"title": "b", "sid": "../x; rm"}])
assert [t["sid"] for t in got] == [SID_OK, ""], got
# per-task edits read the file again: a change Dylan wrote meanwhile survives an edit from a page loaded before it
page = srv.save_tasks([{"title": "x", "id": "t1"}, {"title": "y", "id": "t2"}])
srv.json.dump([{"title": "x", "id": "t1", "status": "Xong"}, {"title": "y", "id": "t2"}, {"title": "z"}],
              open(srv.TASKS_PATH, "w"))  # Dylan, by hand: one done, one added without an id
z_id = srv.load_tasks()[2]["id"]
assert z_id == srv.load_tasks()[2]["id"]  # an id-less task keeps the same id across loads
got = srv.edit_tasks({"op": "set", "id": "t2", "set": {"sid": SID_OK, "status": "Đang làm"}})
assert [(t["title"], t["status"], t["sid"]) for t in got] == [("x", "Xong", ""), ("y", "Đang làm", SID_OK), ("z", "Chờ bồ", "")], got
assert srv.edit_tasks({"op": "set", "id": z_id, "set": {"note": "n"}})[2]["note"] == "n"
got = srv.edit_tasks({"op": "add", "task": {"title": "new", "id": "t1"}})
assert got[0]["title"] == "new" and got[0]["id"] != "t1" and len({t["id"] for t in got}) == 4
assert [t["title"] for t in srv.edit_tasks({"op": "del", "id": "t1"})] == ["new", "y", "z"]
assert refused(srv.edit_tasks, {"op": "set", "id": "t2", "set": {"evil": 1}})
assert refused(srv.edit_tasks, {"op": "set", "id": "t2", "set": {"title": " "}})
print("ok")
