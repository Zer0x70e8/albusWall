#!/usr/bin/env python3
"""Web 界面的端到端冒烟：对着**跑着的真实例**把 HTTP 面走一遍。

为什么要有它
============
``tests/test_web`` 钉的是契约 —— 容器里塞替身服务，证明「请求被翻译成了服务
调用」；``tests/test_web/dom_smoke`` 钉的是界面本体（Node + 极小 DOM）。两者都
不碰真库、真文件、真主循环，于是「服务层真的把这件事做成了吗」这一层没人管：
比如「收藏之后详情页真的读到 is_favorite=true」「软删后 Trash 视图真的有它」
「flush 之后文件真的有那一行」—— 这些只有把主实例真的跑起来、真的发请求才看得
见。2026-12-23 那轮就是靠它查出设置域 / 导入源域的两个 500。

它把 ``/api/*`` 每个端点都调一遍，**带读回验证**：写 → 再从列表/详情读回来。
报错只报 HTTP 状态和一行详情，不抛栈，跑完给一张「N 项 / 失败几项」的清单。

怎么跑
======
先在**隔离目录**里起一个 Web 主实例（别对着自己的真库跑：这个脚本会写库）::

    scripts/run_test_dir.sh --main-loop web &          # 或者自己拼 --main-loop web
    python3 scripts/web_e2e.py                          # 默认 http://127.0.0.1:8730
    python3 scripts/web_e2e.py http://127.0.0.1:8741    # 换端口

它最后会 ``POST /api/app/quit``（整段验证跑完就退出那个实例）。
脚本只依赖标准库，用系统 ``python3`` 跑就行。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8741"

results: list[tuple[bool, str, str]] = []


def call(method: str, path: str, body=None, headers=None, raw=False):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if raw:
                return resp.status, {"content_type": ctype, "bytes": len(payload)}
            return resp.status, json.loads(payload.decode() or "null")
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = text[:200]
        return exc.code, parsed


def check(label: str, ok: bool, detail: str = "") -> None:
    results.append((ok, label, detail))
    print(("  ok   " if ok else "  FAIL ") + label + (f"   {detail}" if detail and not ok else ""))


def expect(label, method, path, status=200, body=None, headers=None, raw=False):
    code, payload = call(method, path, body=body, headers=headers, raw=raw)
    ok = code == status
    check(f"{method} {path} -> {status}", ok, f"got {code}: {str(payload)[:200]}")
    return payload


print("=== 1. 基础 / 静态资源 ===")
expect("health", "GET", "/api/health")
code, shell = call("GET", "/", raw=True)
check("GET / (页面壳)", code == 200 and shell["content_type"].startswith("text/html"), str(shell))
for asset_path in ("/static/css/app.css", "/static/js/app.js", "/static/js/views/detail.js",
                   "/static/icons/albuswall.svg"):
    code, info = call("GET", asset_path, raw=True)
    check(f"GET {asset_path}", code == 200 and info["bytes"] > 0, str(info))

print("\n=== 2. 认证 ===")
status = expect("auth status", "GET", "/api/auth/status")
check("本机回环免令牌", status.get("authenticated") is True and status.get("required") is False, str(status))
link = expect("auth link", "GET", "/api/auth/link")
check("配对链接带令牌", bool(link.get("urls")) and bool(link.get("token")), str(link)[:200])
token = link.get("token", "")
code, payload = call("POST", "/api/auth/session", body={"token": "definitely-wrong"})
check("错误令牌 -> 401", code == 401, f"got {code}")
expect("正确令牌换会话", "POST", "/api/auth/session", body={"token": token})
expect("logout", "POST", "/api/auth/logout")

print("\n=== 3. 相册读 ===")
albums = expect("albums list", "GET", "/api/albums")
titles = [a["title"] for a in albums]
check("四个库视图 + 物理相册都在", len(albums) >= 4, str(titles))
album_all = albums[0]["uuid"]
trash_album = next(a["uuid"] for a in albums if a.get("scope") == "deleted")
hidden_album = next(a["uuid"] for a in albums if a.get("scope") == "hidden")
offline_album = next(a["uuid"] for a in albums if a.get("scope") == "offline")

all_detail = expect("album detail", "GET", f"/api/albums/{album_all}")
check("album detail 带成员数", all_detail.get("asset_count") is not None, str(all_detail)[:200])
code, missing = call("GET", "/api/albums/00000000-0000-4000-8000-0000000000ff")
check("不存在的相册 -> 404", code == 404, f"got {code}")

page = expect("album assets", "GET", f"/api/albums/{album_all}/assets?offset=0&limit=200")
items = page["items"]
check("All 相册有资产", len(items) >= 1, str(page)[:200])
check("total 是数字", isinstance(page.get("total"), int), str(page.get("total")))
if len(items) >= 2:
    paged = expect("album assets paging", "GET", f"/api/albums/{album_all}/assets?offset=1&limit=1")
    check("分页每页 1 条", len(paged["items"]) == 1, str(paged)[:200])
for bad in ("limit=0", "limit=99999"):
    code, _ = call("GET", f"/api/albums/{album_all}/assets?{bad}")
    check(f"非法 {bad} -> 400", code == 400, f"got {code}")
for name, uuid in (("trash", trash_album), ("hidden", hidden_album), ("offline", offline_album)):
    p = expect(f"{name} album assets", "GET", f"/api/albums/{uuid}/assets")
    check(f"{name} 相册可读", isinstance(p.get("items"), list), str(p)[:120])

print("\n=== 4. 资产读 ===")
asset = items[0]
asset_uuid = asset["uuid"]
detail = expect("asset detail", "GET", f"/api/assets/{asset_uuid}?album={album_all}")
check("detail 有 asset / tags / albums / navigation",
      all(k in detail for k in ("asset", "tags", "albums", "navigation")), str(detail)[:200])
nav = detail.get("navigation")
check("navigation 有定位", isinstance(nav, dict) and nav.get("total", 0) >= 1, str(nav))
code, _ = call("GET", "/api/assets/00000000-0000-4000-8000-0000000000ff")
check("不存在的资产 -> 404", code == 404, f"got {code}")

media = expect("asset media", "GET", f"/api/assets/{asset_uuid}/media", raw=True)
check("原图有字节", media["bytes"] > 0, str(media))
code, info = call("GET", f"/api/assets/{asset_uuid}/thumbnail?spec=medium", raw=True)
check("缩略图 medium", code == 200 and info["bytes"] > 0, f"got {code} {info}")
code, info = call("GET", f"/api/assets/{asset_uuid}/thumbnail?spec=small", raw=True)
check("缩略图 small", code == 200 and info["bytes"] > 0, f"got {code} {info}")
code, info = call("GET", f"/api/assets/{asset_uuid}/thumbnail?spec=large", raw=True)
check("缩略图 large", code == 200 and info["bytes"] > 0, f"got {code} {info}")
code, _ = call("GET", f"/api/assets/{asset_uuid}/thumbnail?spec=bogus")
check("非法 spec -> 400", code == 400, f"got {code}")

print("\n=== 5. 资产写 ===")
fav = call("POST", f"/api/assets/{asset_uuid}/favorite", body={"favorite": True})
check("收藏", fav[0] == 200, f"got {fav[0]} {str(fav[1])[:150]}")
reload = expect("favorite 生效读回", "GET", f"/api/assets/{asset_uuid}")
check("收藏状态已改", reload["asset"]["is_favorite"] is True, str(reload["asset"].get("is_favorite")))
call("POST", f"/api/assets/{asset_uuid}/favorite", body={"favorite": False})
reload = expect("取消收藏读回", "GET", f"/api/assets/{asset_uuid}")
check("取消收藏生效", reload["asset"]["is_favorite"] is False, str(reload["asset"].get("is_favorite")))

hid = call("POST", f"/api/assets/{asset_uuid}/hidden", body={"hidden": True})
check("隐藏", hid[0] == 200, f"got {hid[0]} {str(hid[1])[:150]}")
hidden_page = expect("hidden 相册", "GET", f"/api/albums/{hidden_album}/assets")
check("隐藏后出现在 Hidden 视图", any(i["uuid"] == asset_uuid for i in hidden_page["items"]),
      str([i["uuid"] for i in hidden_page["items"]]))
call("POST", f"/api/assets/{asset_uuid}/hidden", body={"hidden": False})
active_page = expect("All 相册（取消隐藏后）", "GET", f"/api/albums/{album_all}/assets")
check("取消隐藏后回到 All", any(i["uuid"] == asset_uuid for i in active_page["items"]), "")

tr = call("POST", f"/api/assets/{asset_uuid}/trash")
check("软删进回收站", tr[0] == 200, f"got {tr[0]} {str(tr[1])[:150]}")
trash_page = expect("trash 相册", "GET", f"/api/albums/{trash_album}/assets")
check("软删后在 Trash 视图", any(i["uuid"] == asset_uuid for i in trash_page["items"]), "")
rs = call("POST", f"/api/assets/{asset_uuid}/restore")
check("从回收站恢复", rs[0] == 200, f"got {rs[0]} {str(rs[1])[:150]}")
back = expect("restore 后 All", "GET", f"/api/albums/{album_all}/assets")
check("恢复后回到 All", any(i["uuid"] == asset_uuid for i in back["items"]), "")

print("\n=== 6. 标签 ===")
new_tag = expect("ensure tag path", "POST", "/api/tags", status=201, body={"path": "e2e/deep/tag"})
tag_uuid = new_tag["uuid"]
check("建标签返回 uuid", bool(tag_uuid), str(new_tag)[:200])
code, _ = call("POST", "/api/tags", body={"path": "  "})
check("空标签路径 -> 400", code == 400, f"got {code}")
tagset = call("POST", f"/api/assets/{asset_uuid}/tags", body={"tags": [tag_uuid]})
check("给资产设标签", tagset[0] == 200, f"got {tagset[0]} {str(tagset[1])[:150]}")
after = expect("asset detail（标签后）", "GET", f"/api/assets/{asset_uuid}")
check("标签已挂上", any(t["uuid"] == tag_uuid for t in after["tags"]), str(after["tags"])[:200])
filtered = expect("album assets ?tag=", "GET", f"/api/albums/{album_all}/assets?tag={tag_uuid}")
check("按标签过滤出 1 条", len(filtered["items"]) == 1, str(filtered)[:200])
suggest = expect("tag search（挂上资产后）", "GET", "/api/tags?q=e2e")
check("标签搜索命中", any(s["uuid"] == tag_uuid for s in suggest), str(suggest)[:200])
suggest2 = expect("tag search 带相册", "GET", f"/api/tags?q=e2e&album={album_all}")
check("带相册的标签搜索命中", any(s["uuid"] == tag_uuid for s in suggest2), str(suggest2)[:200])
call("POST", f"/api/assets/{asset_uuid}/tags", body={"tags": []})
after = expect("清掉标签", "GET", f"/api/assets/{asset_uuid}")
check("标签已清空", after["tags"] == [], str(after["tags"])[:200])


def _flatten(nodes: list, out: list | None = None) -> list:
    """标签树 → 扁平清单（找节点用）。"""
    out = [] if out is None else out
    for node in nodes:
        out.append(node)
        _flatten(node.get("children", []), out)
    return out


print("\n=== 6b. 标签整理（树 / 新建 / 改名 / 删除）===")
tree = expect("tag tree", "GET", "/api/tags/tree")
check("树有 total 与 roots", isinstance(tree.get("total"), int) and isinstance(tree.get("roots"), list),
      str(tree)[:160])
code, _ = call("GET", "/api/tags/tree?orphan=nonsense")
check("非法 orphan 策略 -> 400", code == 400, f"got {code}")

root_tag = expect("create root tag", "POST", "/api/tags", status=201,
                  body={"name": "e2e-root"})
root_uuid = root_tag["uuid"]
check("新建根标签返回 uuid + 路径", bool(root_uuid) and root_tag.get("path") == "e2e-root",
      str(root_tag)[:200])
child_tag = expect("create child tag", "POST", "/api/tags", status=201,
                   body={"name": "child", "parent": root_uuid})
child_uuid = child_tag["uuid"]
check("子标签路径带父名", child_tag.get("path") == "e2e-root/child", str(child_tag)[:200])
code, conflict = call("POST", "/api/tags", body={"name": "e2e-root"})
check("同层重名 -> 400（人话消息）", code == 400 and "conflict" in str(conflict).lower(),
      f"got {code} {str(conflict)[:150]}")

tree = expect("tag tree（建完读回）", "GET", "/api/tags/tree")
roots_with_name = [n for n in tree["roots"] if n["label"] == "e2e-root"]
check("新标签出现在树里", len(roots_with_name) == 1, str([n["label"] for n in tree["roots"]])[:200])
node = roots_with_name[0] if roots_with_name else {}
check("父节点带着子层与计数",
      [c["label"] for c in node.get("children", [])] == ["child"]
      and node.get("child_count") == 1 and node.get("path") == "e2e-root",
      str(node)[:250])

renamed = expect("rename tag", "PATCH", f"/api/tags/{root_uuid}", body={"name": "e2e-renamed"})
check("改名后路径跟着变", renamed.get("path") == "e2e-renamed", str(renamed)[:200])
code, _ = call("PATCH", f"/api/tags/{root_uuid}", body={"name": "   "})
check("空新名 -> 400", code == 400, f"got {code}")
code, _ = call("PATCH", "/api/tags/00000000-0000-4000-8000-0000000000ff", body={"name": "x"})
check("改名不存在的标签 -> 404", code == 404, f"got {code}")
tree = expect("tag tree（改名后）", "GET", "/api/tags/tree")
check("树里的名字跟着改", "e2e-renamed" in [n["label"] for n in tree["roots"]],
      str([n["label"] for n in tree["roots"]])[:200])

blocked, blocked_body = call("DELETE", f"/api/tags/{root_uuid}")
check("有子标签不带 cascade -> 409", blocked == 409, f"got {blocked} {str(blocked_body)[:150]}")
check("409 正文带子标签列表",
      isinstance(blocked_body, dict)
      and len((blocked_body.get("detail") or {}).get("children") or []) == 1,
      str(blocked_body)[:200])
code, still = call("GET", "/api/tags/tree")
check("被 409 拦下后标签还在", "e2e-renamed" in [n["label"] for n in still["roots"]], "")
cascaded = expect("delete tag（级联）", "DELETE", f"/api/tags/{root_uuid}?cascade=true")
check("级联删除返回 deleted", cascaded.get("deleted") is True, str(cascaded))
tree = expect("tag tree（删完读回）", "GET", "/api/tags/tree")
left = [n["label"] for n in _flatten(tree["roots"])]
check("整棵子树都没了", not any(name.startswith("e2e-renamed") for name in left), str(left)[:200])
code, _ = call("DELETE", "/api/tags/00000000-0000-4000-8000-0000000000ff")
check("删不存在的标签 -> 404", code == 404, f"got {code}")
check("孤儿清单是个列表", isinstance(tree.get("orphans"), list), str(tree.get("orphans"))[:120])

print("\n=== 7. 相册写 + 归属 ===")
created = expect("create album", "POST", "/api/albums", status=201,
                 body={"title": "E2E album", "description": "made by e2e"})
album_uuid = created["uuid"]
members = call("POST", f"/api/assets/{asset_uuid}/albums", body={"albums": [album_uuid]})
check("把资产加进相册", members[0] == 200, f"got {members[0]} {str(members[1])[:150]}")
in_album = expect("新相册里的资产", "GET", f"/api/albums/{album_uuid}/assets")
check("新相册有 1 张", len(in_album["items"]) == 1, str(in_album)[:200])
detail2 = expect("资产详情（入册后）", "GET", f"/api/assets/{asset_uuid}")
check("详情里列出所属相册", any(a["uuid"] == album_uuid for a in detail2["albums"]), str(detail2["albums"])[:200])
members = call("POST", f"/api/assets/{asset_uuid}/albums", body={"albums": []})
check("把资产移出相册", members[0] == 200, f"got {members[0]} {str(members[1])[:150]}")
in_album = expect("移出后新相册", "GET", f"/api/albums/{album_uuid}/assets")
check("新相册空了", in_album["items"] == [], str(in_album)[:200])
patched = expect("patch album", "PATCH", f"/api/albums/{album_uuid}",
                 body={"title": "E2E album renamed", "description": "patched"})
check("标题已改", patched["title"] == "E2E album renamed", str(patched)[:200])
code, _ = call("PATCH", f"/api/albums/{album_uuid}", body={})
check("空 PATCH -> 400", code == 400, f"got {code}")
deleted = expect("delete album", "DELETE", f"/api/albums/{album_uuid}")
check("删除返回 deleted", deleted.get("deleted") in (True, 1), str(deleted))
code, _ = call("GET", f"/api/albums/{album_uuid}")
check("删除后 404", code == 404, f"got {code}")

print("\n=== 8. 导入源 ===")
sources = expect("sources list", "GET", "/api/sources")
check("列表有源", len(sources) >= 1, str(sources)[:120])
check("每项带 form + availability", all("form" in s and "availability" in s for s in sources), "")
source_id = sources[0]["id"]
one = expect("source detail", "GET", f"/api/sources/{source_id}")
check("详情有表单字段", "source_path" in one["form"], str(one)[:200])
code, _ = call("GET", "/api/sources/9999")
check("不存在的源 -> 404", code == 404, f"got {code}")
new_source = expect("create source", "POST", "/api/sources", status=201, body={
    "title": "E2E source",
    "source_path": "/data/myCode/py/albuswall/test_dir/temp/demo_photos",
    "description": "from e2e",
    "tags": ["e2e", "demo"],
    "file_types": "jpg, png",
})
sid = new_source["id"]
created_src = expect("source detail（新建后）", "GET", f"/api/sources/{sid}")
form = created_src["form"]
check("新建源字段落库", form["title"] == "E2E source" and form["tags"] == ["e2e", "demo"]
      and form["file_types"] == ["jpg", "png"], str(form)[:250])
patched_src = expect("patch source", "PATCH", f"/api/sources/{sid}",
                     body={"title": "E2E source renamed", "description": "patched"})
check("PATCH 只改传了的字段（source_path 保留）",
      patched_src["form"]["title"] == "E2E source renamed"
      and patched_src["form"]["source_path"].endswith("demo_photos"), str(patched_src["form"])[:250])
empty_path, _ = call("POST", "/api/sources", body={"title": "bad", "source_path": ""})
check("空 source_path -> 400", empty_path == 400, f"got {empty_path}")
missing_path, mk_body = call("POST", "/api/sources", body={"title": "later", "source_path": "/no/such/path/xyz"})
check("暂时不存在的路径可以建源（等挂载）", missing_path == 201, f"got {missing_path} {str(mk_body)[:120]}")
if missing_path == 201:
    call("DELETE", f"/api/sources/{mk_body['id']}")
code, _ = call("PATCH", f"/api/sources/{sid}", body={"import_rules": "{not json"})
check("坏 import_rules -> 400", code == 400, f"got {code}")
expect("delete source", "DELETE", f"/api/sources/{sid}")
code, _ = call("GET", f"/api/sources/{sid}")
check("删除后 404", code == 404, f"got {code}")

print("\n=== 9. 设置 ===")
settings = expect("settings list", "GET", "/api/settings")
check("设置项成堆", len(settings) > 10, str(len(settings)))
by_name = {s["name"]: s for s in settings}
target = by_name.get("ui.theme") or settings[0]
name = target["name"]
original = target["value"]
new_value = "dark" if original != "dark" else "default"
written = call("POST", f"/api/settings/{name}", body={"value": new_value, "namespace": target["namespace"]})
check("写设置", written[0] == 200, f"got {written[0]} {str(written[1])[:200]}")
check("写后值变了且标脏", written[1].get("value") == new_value and written[1].get("dirty") is True,
      str(written[1])[:200])
listed = expect("settings list（写后）", "GET", "/api/settings")
now = next(s for s in listed if s["name"] == name and s["namespace"] == target["namespace"])
check("列表里读到新值", now["value"] == new_value, str(now.get("value")))
flushed = call("POST", "/api/settings/flush")
check("flush 落盘", flushed[0] == 200, f"got {flushed[0]} {str(flushed[1])[:200]}")
reset = call("DELETE", f"/api/settings/{name}?namespace={target['namespace']}")
check("恢复默认", reset[0] == 200, f"got {reset[0]} {str(reset[1])[:200]}")
int_setting = next((s["name"] for s in listed if s["type_name"] == "int"), None)
if int_setting is not None:
    code, payload = call("POST", f"/api/settings/{int_setting}", body={"value": "abc"})
    check("值转不出来 -> 400（人话消息）", code == 400 and "invalid value" in str(payload),
          f"got {code} {str(payload)[:160]}")
code, payload = call("POST", "/api/settings/no.such.setting", body={"value": "x"})
check("写不存在的设置 -> 400（人话消息）", code == 400 and "unknown setting" in str(payload),
      f"got {code} {str(payload)[:160]}")
code, payload = call("DELETE", "/api/settings/no.such.setting")
check("重置不存在的设置 -> 400", code == 400 and "unknown setting" in str(payload),
      f"got {code} {str(payload)[:160]}")

print("\n=== 10. 其它 ===")
code, docs = call("GET", "/docs", raw=True)
check("GET /docs", code == 200, str(docs))
code, schema = call("GET", "/openapi.json")
paths = sorted(schema.get("paths", {}).keys()) if isinstance(schema, dict) else []
check("openapi 暴露全部路由", len(paths) >= 20, str(len(paths)))

print("\n=== 11. 退出 ===")
quit_out = call("POST", "/api/app/quit")
check("quit 返回 200", quit_out[0] == 200, f"got {quit_out[0]} {str(quit_out[1])[:200]}")

failed = [r for r in results if not r[0]]
print(f"\n合计 {len(results)} 项，失败 {len(failed)} 项")
for _, label, detail in failed:
    print(f"  FAIL {label}  {detail}")
sys.exit(1 if failed else 0)
