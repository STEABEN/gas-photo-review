"""Local photo annotation editor. Python 3.8+, no third-party dependencies."""
import argparse
import copy
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import threading
from urllib.parse import urlparse, unquote
import xml.etree.ElementTree as ET
import zipfile
from curation import export_dataset

BASE = Path(__file__).resolve().parent
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RESULTS = ["符合", "不符合", "需复核", "AI无法可靠判定"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic_bytes(path, content):
    temporary = path.with_name(path.name + ".review-tmp")
    with temporary.open("wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def aggregate(data):
    photos = data["photos"]
    summary = data["summary"]
    summary.update(total=len(photos), negative_samples=sum(p["is_negative"] for p in photos),
                   by_result=dict(Counter(p["overall_result"] for p in photos)),
                   by_type=dict(Counter(p["image_type"] for p in photos)),
                   by_source_folder=dict(Counter(p["source_folder"] for p in photos)),
                   photo_level_review_required=sum(p["photo_level_review_required"] for p in photos),
                   photo_check_rows=sum(len(p["criteria"]) for p in photos))


def patch_workbook(source, output, data):
    """Patch existing worksheet cells, retaining the other ZIP members and styles."""
    by_id = {str(p["id"]): p for p in data["photos"]}
    shared = []
    with zipfile.ZipFile(source) as original:
        if "xl/sharedStrings.xml" in original.namelist():
            shared = ["".join(n.itertext()) for n in ET.fromstring(original.read("xl/sharedStrings.xml"))]

        def value(cell):
            v = cell.find(NS + "v")
            if cell.get("t") == "s":
                return shared[int(v.text)] if v is not None else ""
            if cell.get("t") == "inlineStr":
                return "".join(cell.find(NS + "is").itertext())
            return v.text if v is not None else ""

        def set_values(row, values):
            cells = {c.get("r").rstrip("0123456789"): c for c in row}
            for column, val in values.items():
                cell = cells.get(column)
                if cell is None:
                    cell = ET.SubElement(row, NS + "c", r=column + row.get("r"))
                for child in list(cell):
                    cell.remove(child)
                if isinstance(val, int):
                    cell.attrib.pop("t", None)
                    ET.SubElement(cell, NS + "v").text = str(val)
                else:
                    cell.set("t", "inlineStr")
                    text = ET.SubElement(ET.SubElement(cell, NS + "is"), NS + "t")
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text.text = str(val)
            row[:] = sorted(row, key=lambda c: (len(c.get("r").rstrip("0123456789")),
                                                c.get("r").rstrip("0123456789")))

        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for member in original.infolist():
                content = original.read(member.filename)
                if member.filename in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml"):
                    tree = ET.fromstring(content)
                    for row in tree.findall(".//" + NS + "row"):
                        if int(row.get("r")) < 5:
                            continue
                        cells = {c.get("r").rstrip("0123456789"): value(c) for c in row}
                        if member.filename.endswith("sheet1.xml"):
                            group = [p for p in data["photos"] if p["image_type"] == cells.get("A")]
                            if cells.get("A") in ("合计", "总计"):
                                group = data["photos"]
                            if group:
                                counts = Counter(p["overall_result"] for p in group)
                                set_values(row, dict(B=len(group), C=sum(p["is_negative"] for p in group),
                                                     D=counts["有问题"], E=counts["需复核"], F=counts["未发现明显问题"]))
                        elif cells.get("A") in by_id:
                            p = by_id[cells["A"]]
                            if member.filename.endswith("sheet2.xml"):
                                join = lambda key: "、".join(map(str, p[key]))
                                set_values(row, dict(C="是" if p["is_negative"] else "否",
                                    D=p["overall_result"], E=p["problem_summary"],
                                    F=join("failed_items"), G=join("review_items"), H=join("ai_limited_items")))
                            else:
                                criterion = next(c for c in p["criteria"] if str(c["item"]) == cells["D"])
                                set_values(row, dict(C="是" if p["is_negative"] else "否",
                                                     F=criterion["result"], G=criterion["evidence"]))
                    content = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
                archive.writestr(member, content)


class Store:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.selection_path = data_dir / "照片筛选记录.json"
        self.export_root = data_dir / "筛选结果"
        self.json_path = next(data_dir.glob("confirmed_reannotation_20261127/**/已归档照片_重新标注.json"))
        self.xlsx_path = self.json_path.with_suffix(".xlsx")
        self.journal = self.json_path.parent / ".review-transaction.json"
        self.lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.recover()
        self.data = json.loads(self.json_path.read_text(encoding="utf-8-sig"))
        self.versions = self.version()
        index = defaultdict(list)
        for path in (data_dir / "按拍摄项分类").rglob("*"):
            if path.is_file():
                index[path.name].append(path)
        self.images = {}
        for p in self.data["photos"]:
            candidates = index[Path(p["relative_path"]).name]
            exact = [path for path in candidates if path.as_posix().endswith(p["relative_path"])]
            chosen = exact or candidates
            self.images[p["id"]] = chosen[0] if len(chosen) == 1 else None

    def version(self):
        return digest(self.json_path), digest(self.xlsx_path)

    def recover(self):
        if self.journal.exists():
            transaction = json.loads(self.journal.read_text(encoding="utf-8"))
            for destination in (self.xlsx_path, self.json_path):
                pending = destination.parent / transaction[destination.suffix]
                if pending.exists():
                    os.replace(pending, destination)
            self.journal.unlink()

    def public(self):
        selection = self.selection()
        return dict(data=self.data, token=self.token, version=self.versions[0],
                    matched=sum(p is not None for p in self.images.values()),
                    missing=[key for key, path in self.images.items() if path is None],
                    json_path=str(self.json_path), xlsx_path=str(self.xlsx_path),
                    selection=selection, exports=self.exports(), export_root=str(self.export_root))

    def selection(self):
        if self.selection_path.exists():
            return json.loads(self.selection_path.read_text(encoding="utf-8"))
        return dict(ids=[], version=0)

    def exports(self):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(self.export_root.glob("筛选照片_*/导出记录.json"), reverse=True)]

    def export_data(self, name):
        if name not in {item["name"] for item in self.exports()}:
            raise ValueError("导出批次不存在")
        return json.loads((self.export_root / name / "标注信息.json").read_text(encoding="utf-8"))

    def curate(self, request):
        with self.lock:
            selection = self.selection()
            if request.get("selection_version") != selection["version"]:
                raise ValueError("选择记录已在其他页面更新，请刷新页面后重试。")
            known = {p["id"] for p in self.data["photos"]}
            if self.selection_path.exists():
                ids = set(selection["ids"]) & known
            else:
                ids = set()
            changes = request.get("ids")
            if not isinstance(changes, list) or any(type(i) is not int or i not in known for i in changes):
                raise ValueError("选择的照片编号无效")
            if type(request.get("selected")) is not bool:
                raise ValueError("选择状态无效")
            if request["selected"]:
                ids.update(changes)
            else:
                ids.difference_update(changes)
            selection = dict(ids=sorted(ids), version=selection["version"] + 1,
                             updated_at=datetime.now().astimezone().isoformat())
            atomic_bytes(self.selection_path, json.dumps(selection, ensure_ascii=False, indent=2).encode("utf-8"))
            return dict(selection=selection)

    def export_selected(self, request):
        with self.lock:
            self.refresh()
            selection = self.selection()
            if request.get("selection_version") != selection["version"]:
                raise ValueError("选择记录已变化，请刷新页面后重试。")
            if request.get("version") != self.versions[0]:
                raise ValueError("标注文件已变化，请刷新页面确认后导出。")
            manifest = export_dataset(self.export_root, self.data, self.images,
                                      set(selection["ids"]), self.versions[0])
            return dict(exported=manifest, exports=self.exports(),
                        path=str(self.export_root / manifest["name"]))

    def refresh(self):
        self.recover()
        versions = self.version()
        if versions != self.versions:
            self.data = json.loads(self.json_path.read_text(encoding="utf-8-sig"))
            self.versions = versions

    def save(self, request):
        with self.lock:
            self.recover()
            if self.version() != self.versions or request.get("version") != self.versions[0]:
                raise ValueError("文件已被其他页面或程序修改，请先刷新页面后重新编辑。")
            updated = copy.deepcopy(self.data)
            photo = next(p for p in updated["photos"] if p["id"] == request["id"])
            incoming = request["photo"]
            if type(incoming["is_negative"]) is not bool:
                raise ValueError("负样本字段无效")
            if len(incoming["criteria"]) != len(photo["criteria"]):
                raise ValueError("标准项数量不一致")
            for old, new in zip(photo["criteria"], incoming["criteria"]):
                if old["item"] != new["item"] or new["result"] not in RESULTS:
                    raise ValueError("标准项或判定无效")
                if not isinstance(new["evidence"], str) or len(new["evidence"]) > 10000:
                    raise ValueError("判定依据过长")
                old.update(result=new["result"], evidence=new["evidence"])
            if not isinstance(incoming["problem_summary"], str) or len(incoming["problem_summary"]) > 20000:
                raise ValueError("摘要过长")
            photo.update(is_negative=incoming["is_negative"], problem_summary=incoming["problem_summary"])
            for key, result in (("failed_items", "不符合"), ("review_items", "需复核"),
                                ("ai_limited_items", "AI无法可靠判定")):
                photo[key] = [c["item"] for c in photo["criteria"] if c["result"] == result]
            photo_reviews = [item for item in photo["review_items"] if item != 22]
            photo["overall_result"] = ("有问题" if photo["failed_items"] else
                                       "需复核" if photo_reviews else "未发现明显问题")
            photo["photo_level_review_required"] = bool(photo_reviews or photo["ai_limited_items"])
            photo["group_completeness_review_required"] = 22 in photo["review_items"]
            photo["review_revision"] = photo.get("review_revision", 0) + 1
            photo["last_edited_at"] = datetime.now().astimezone().isoformat()
            aggregate(updated)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup = self.json_path.parent / "review_backups" / stamp
            backup.mkdir(parents=True)
            for path in (self.json_path, self.xlsx_path):
                shutil.copy2(path, backup / path.name)
            pending_xlsx = self.xlsx_path.with_name(".review-pending.xlsx")
            pending_json = self.json_path.with_name(".review-pending.json")
            try:
                patch_workbook(self.xlsx_path, pending_xlsx, updated)
                atomic_bytes(pending_json, (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
                if self.version() != self.versions:
                    raise ValueError("源文件在保存期间发生变化，请刷新页面。")
                atomic_bytes(self.journal, json.dumps({".xlsx": pending_xlsx.name, ".json": pending_json.name}).encode())
                self.recover()
            except PermissionError as error:
                raise ValueError("无法写入标注文件，请关闭正在打开该 Excel 的程序后重试。") from error
            self.data, self.versions = updated, self.version()
            return self.public()


class Handler(BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        if self.headers.get("Host") not in (
                "127.0.0.1:" + str(self.server.server_port),
                "localhost:" + str(self.server.server_port)):
            self.send_error(403)
            return False
        return True

    def respond(self, code, content, content_type="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/data":
            with self.server.store.lock:
                try:
                    self.server.store.refresh()
                    self.respond(200, json.dumps(self.server.store.public(), ensure_ascii=False).encode())
                except (OSError, ValueError):
                    self.respond(503, json.dumps(dict(error="标注文件暂不可读，请关闭 Excel 后刷新。"), ensure_ascii=False).encode())
        elif path.startswith("/api/export/"):
            try:
                self.respond(200, json.dumps(self.server.store.export_data(path.split("/")[-1]),
                                            ensure_ascii=False).encode())
            except (ValueError, OSError):
                self.respond(404, b'{"error":"Export unavailable"}')
        elif path.startswith("/export-image/"):
            try:
                _, _, name, photo_id = path.split("/")
                data = self.server.store.export_data(name)
                photo = next(p for p in data["photos"] if p["id"] == int(photo_id))
                folder = (self.server.store.export_root / name).resolve()
                image = (folder / photo["relative_path"]).resolve()
                if folder not in image.parents:
                    raise ValueError("Invalid image path")
                self.respond(200, image.read_bytes(), mimetypes.guess_type(image.name)[0] or "image/jpeg")
            except (ValueError, StopIteration, OSError):
                self.respond(404, b'{"error":"Image unavailable"}')
        elif path.startswith("/image/"):
            try:
                image = self.server.store.images[int(path.split("/")[-1])]
                self.respond(200, image.read_bytes(), mimetypes.guess_type(image.name)[0] or "image/jpeg")
            except (ValueError, KeyError, AttributeError, OSError):
                self.respond(404, b'{"error":"Image unavailable"}')
        elif path in ("/", "/app.js", "/style.css"):
            file = BASE / ("index.html" if path == "/" else path[1:])
            self.respond(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] + "; charset=utf-8")
        else:
            self.respond(404, b"{}")

    def do_POST(self):
        if self.path not in ("/api/save", "/api/selection", "/api/export"):
            return self.respond(404, b"{}")
        if self.headers.get("X-Review-Token") != self.server.store.token:
            return self.respond(403, b"{}")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length < 200000:
                raise ValueError("请求过大或为空")
            request = json.loads(self.rfile.read(length))
            action = {"/api/save": self.server.store.save,
                      "/api/selection": self.server.store.curate,
                      "/api/export": self.server.store.export_selected}[self.path]
            result = action(request)
            self.respond(200, json.dumps(result, ensure_ascii=False).encode())
        except (ValueError, KeyError, StopIteration, TypeError) as error:
            self.respond(409, json.dumps(dict(error=str(error)), ensure_ascii=False).encode())
        except Exception:
            import traceback
            traceback.print_exc()
            self.respond(500, json.dumps(dict(error="保存失败，请检查终端日志。"), ensure_ascii=False).encode())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=BASE.parent / "数据")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    store = Store(args.data_dir.resolve())
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.store = store
    print(f"Photo review ready: http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
