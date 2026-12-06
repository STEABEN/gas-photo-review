"""Persistent manual selection and self-contained dataset snapshots."""
from collections import Counter
import copy
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def safe_component(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(". ")
    return value[:100] or "未分类"


def write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        for row in rows:
            # Keep descriptive text literal when opened in spreadsheet applications.
            writer.writerow(["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@"))
                             else v for v in row])


def export_dataset(root, data, images, ids, annotation_version):
    photos = [p for p in data["photos"] if p["id"] in ids]
    if not photos:
        raise ValueError("请先选择需要导出的照片。")
    if len(photos) != len(ids):
        raise ValueError("选中记录已变化，请刷新后重试。")
    missing = [p["id"] for p in photos if not images.get(p["id"]) or not images[p["id"]].is_file()]
    if missing:
        raise ValueError("以下照片无法读取，导出已停止：" + "、".join(map(str, missing)))
    root.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("筛选照片_%Y%m%d_%H%M%S_") + secrets.token_hex(3)
    destination = root / name
    snapshot = copy.deepcopy(data)
    snapshot["photos"] = copy.deepcopy(photos)
    created = datetime.now().astimezone().isoformat()
    snapshot["export_info"] = dict(name=name, created_at=created, source_annotation_version=annotation_version,
                                   selection_method="页面人工选择")
    with tempfile.TemporaryDirectory(prefix=".export-", dir=root) as temporary:
        staging = Path(temporary)
        for photo in snapshot["photos"]:
            source = images[photo["id"]]
            relative = Path("照片") / safe_component(photo["image_type"]) / (
                str(photo["id"]) + "_" + safe_component(source.name))
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            checksum = hashlib.sha256(target.read_bytes()).hexdigest()
            if hashlib.sha256(source.read_bytes()).hexdigest() != checksum:
                raise ValueError("照片在导出期间发生变化，请重试。")
            photo["source_relative_path"] = photo["relative_path"]
            photo["relative_path"] = relative.as_posix()
            photo["exported_image_sha256"] = checksum
            write_json(target.with_suffix(target.suffix + ".json"), photo)
        selected = snapshot["photos"]
        snapshot["summary"] = dict(
            total=len(selected), negative_samples=sum(p["is_negative"] for p in selected),
            by_result=dict(Counter(p["overall_result"] for p in selected)),
            by_type=dict(Counter(p["image_type"] for p in selected)),
            by_source_folder=dict(Counter(p["source_folder"] for p in selected)),
            photo_check_rows=sum(len(p["criteria"]) for p in selected),
            photo_level_review_required=sum(p["photo_level_review_required"] for p in selected),
            exact_duplicate_photos=sum(n for n in Counter(p["exported_image_sha256"] for p in selected).values() if n > 1))
        write_json(staging / "标注信息.json", snapshot)
        write_csv(staging / "照片清单.csv",
                  ["照片编号", "拍摄项", "图片路径", "总体判定", "负样本", "描述摘要", "来源路径", "图片SHA256"],
                  ([p["id"], p["image_type"], p["relative_path"], p["overall_result"],
                    "是" if p["is_negative"] else "否", p["problem_summary"],
                    p["source_relative_path"], p["exported_image_sha256"]] for p in selected))
        write_csv(staging / "逐项标注.csv",
                  ["照片编号", "拍摄项", "图片路径", "标准项", "适用范围", "要求", "判定", "依据描述"],
                  ([p["id"], p["image_type"], p["relative_path"], c["item"], c["scope"],
                    c["requirement"], c["result"], c["evidence"]]
                   for p in selected for c in p["criteria"]))
        manifest = dict(name=name, created_at=created, count=len(selected),
                        by_type=snapshot["summary"]["by_type"])
        write_json(staging / "导出记录.json", manifest)
        os.replace(staging, destination)
    return manifest
