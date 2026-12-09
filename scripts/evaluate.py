"""Reproducible retrieval evaluation; labels and visual judgments stay separate."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
from importlib.metadata import version
import json
import platform
from pathlib import Path
from statistics import mean, median
from time import perf_counter
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.common.config import AppConfig, PROFILE_SETTINGS, default_weights_for
from backend.core.features import extract_features
from backend.services.ingestion import IngestionService
from backend.common.models import Weights
from backend.core.preprocessing import preprocess_image
from backend.storage.repository import Repository
from backend.core.similarity import normalize_weights, compare_features, rank_scored_candidates

# Tính phân vị 95 của danh sách giá trị; trả về rỗng nếu không có dữ liệu.
def percentile95(values):
    return float(np.percentile(values, 95)) if values else ""


# Kiểm tra query không trùng gallery, không lặp và đã được duyệt; lỗi thì ném ngoại lệ.
def validate_query_split(rows, records):
    if not rows:
        raise ValueError("The requested evaluation split is empty")
    groups = {record["group_id"] for record in records if record["split"] == "gallery"}
    paths = {record["original_path"] for record in records if record["split"] == "gallery"}
    seen = set()
    for row in rows:
        if row["group_id"] in groups or row["relative_path"] in paths:
            raise ValueError(f"Query overlaps gallery: {row['relative_path']}")
        if row["relative_path"] in seen:
            raise ValueError(f"Duplicate query: {row['relative_path']}")
        seen.add(row["relative_path"])
        if row["quality_status"] != "approved":
            raise ValueError(f"Query has not been approved: {row['relative_path']}")


def archived_gallery_records(config, records, candidates):
    """Join the current candidate list to the optional historical provenance."""
    if not records:
        return []
    originals = load_query_originals(config, config.source_manifest_path) if config.source_manifest_path.exists() else {}
    active = {candidate.image_id for candidate in candidates}
    archive = []
    for record in records:
        if record['image_id'] not in active:
            continue
        mask = config.resolve_data_path(record['cutout_path']).read_bytes()
        processed = preprocess_image(mask, preprocess_version=config.preprocess_version)
        original = originals.get(record['source_path'], {})
        archive.append({**record, 'split': 'gallery', 'group_id': original.get('group_id', record['source_path']),
                        'original_path': record['cutout_path'], 'original_sha256': sha256(mask).hexdigest(),
                        'processed_sha256': processed.pixel_sha256})
    return archive


def parse_weight_overrides(spec, weights):
    """Phân tích 'TÊN:khóa=giá_trị,khóa=giá_trị;...' thành các bộ trọng số thử nghiệm.

    Mỗi biến thể bắt đầu từ trọng số mặc định rồi ghi đè các khóa được nêu; giá trị
    được chuẩn hoá lúc xếp hạng như mọi run khác. Dùng để quét độ nhạy (ví dụ hạ dần
    trọng số một nhóm) mà không đổi trọng số mặc định của ứng dụng.
    """
    variants = {}
    for chunk in spec.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" not in chunk:
            raise ValueError(f"Biến thể trọng số thiếu dấu ':': {chunk}")
        name, assignments = chunk.split(":", 1)
        name = name.strip().upper()
        if not name or name in variants:
            raise ValueError(f"Tên biến thể trống hoặc trùng: {name}")
        values = dict(weights)
        for assignment in assignments.split(","):
            assignment = assignment.strip()
            if "=" not in assignment:
                raise ValueError(f"Biến thể trọng số thiếu dấu '=': {assignment}")
            key, value = assignment.split("=", 1)
            key = key.strip()
            if key not in values:
                raise ValueError(f"Khóa trọng số không thuộc cấu hình: {key}")
            try:
                values[key] = float(value)
            except ValueError as exc:
                raise ValueError(f"Trọng số không phải số: {value}") from exc
        variants[name] = Weights.from_dict(values)
    if not variants:
        raise ValueError("Không có biến thể trọng số nào được khai báo")
    return variants


def load_query_originals(config, manifest_path):
    """Tra nguồn ảnh truy vấn theo đường dẫn ảnh hoặc đường dẫn mask của nó."""
    from backend.common.config import OFFICIAL_MASK_DIRECTORY
    originals = {}
    with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
        for source in csv.DictReader(stream):
            originals[source["relative_path"]] = source
            source_path = config.resolve_data_path(source['relative_path'])
            if source_path.is_relative_to(config.source_root.resolve()):
                name = source_path.relative_to(config.source_root.resolve())
                for directory in ('background_removed', 'background_removed-test'):
                    cutout = Path(directory) / OFFICIAL_MASK_DIRECTORY / name.parent / (name.name + '.png')
                    originals[cutout.as_posix()] = source
    return originals


# Chạy nhiều bộ trọng số trên cùng tập query, trả về dòng per-query và metrics tổng hợp.
def evaluate_runs(rows, runs, config, bundle, candidates, gallery_pixel_hashes=(), gallery_byte_hashes=(),
                  originals=None):
    per_query_rows = []
    known_species = {candidate.species_name.casefold() for candidate in candidates if candidate.species_name}
    accumulators = {key: {"p5": [], "latencies": [], "failed": 0, "by_label": {}, "known_total": 0,
                          "top1": [], "top5": []} for key in runs}
    if originals is None:
        originals = load_query_originals(config, config.source_manifest_path)
    from backend.services.processing_service import DatasetProcessingService
    processing = DatasetProcessingService(config)
    for index, row in enumerate(rows, 1):
        known = row["species_name"].casefold() in known_species
        for values in accumulators.values():
            values["known_total"] += int(known)
        base = {"query_key": row["relative_path"], "query_group_id": row["group_id"], "query_species": row["species_name"]}
        try:
            start = perf_counter()
            query_row = originals[row["relative_path"]]
            payload = config.resolve_data_path(query_row["relative_path"]).read_bytes()
            crop = IngestionService._crop_from_row(query_row)
            payload = processing.query_cutout(payload, crop)
            crop = None
            processed = preprocess_image(payload, crop, preprocess_version=config.preprocess_version)
            if processed.pixel_sha256 in gallery_pixel_hashes or sha256(payload).hexdigest() in gallery_byte_hashes:
                raise ValueError(f"Query pixels/bytes overlap gallery: {row['relative_path']}")
            query_features = extract_features(processed, bundle)
            components = [compare_features(query_features, candidate.features, Weights()) for candidate in candidates]
            shared_ms = (perf_counter() - start) * 1000
        except Exception as exc:
            if "overlap gallery" in str(exc):
                raise
            for run_id in runs:
                accumulators[run_id]["failed"] += 1
                per_query_rows.append({"run_id": run_id, **base, "rank": "", "image_id": "", "candidate_species": "",
                                       "scores_json": "", "total": "", "same_species": "", "latency_ms": "", "error": str(exc)})
            continue
        for run_id, weights in runs.items():
            start = perf_counter()
            items = rank_scored_candidates(candidates, components, weights, 5)
            latency = shared_ms + (perf_counter() - start) * 1000
            accumulators[run_id]["latencies"].append(latency)
            matches = 0
            first_hit = False
            for item in items:
                same = bool(item.species_name and item.species_name.casefold() == row["species_name"].casefold()) if known else None
                if item.rank == 1:
                    first_hit = same is True
                matches += int(same is True)
                per_query_rows.append({"run_id": run_id, **base, "rank": item.rank, "image_id": item.image_id,
                                       "candidate_species": item.species_name, "scores_json": json.dumps(item.scores.as_dict(), sort_keys=True),
                                       "total": item.scores.total, "same_species": "" if same is None else int(same),
                                       "latency_ms": latency, "error": ""})
            if known:
                values = accumulators[run_id]
                values["p5"].append(matches / 5)
                values["top1"].append(int(first_hit))
                values["top5"].append(int(matches > 0))
                values["by_label"].setdefault(row["species_name"], []).append(matches / 5)
        if index % 10 == 0:
            print(f"Evaluated {index}/{len(rows)} queries", flush=True)
    metrics = []
    for run_id, weights in runs.items():
        values = accumulators[run_id]
        metrics.append({"run_id": run_id, "n_queries": len(rows), "n_failed": values["failed"],
                        "n_known_queries": len(values["p5"]),
                        "top1_accuracy": mean(values["top1"]) if values["top1"] else "",
                        "top5_accuracy": mean(values["top5"]) if values["top5"] else "",
                        "mean_same_species_p5": mean(values["p5"]) if values["p5"] else "",
                        "mean_all_known_p5": sum(values["p5"]) / values["known_total"] if values["known_total"] else "",
                        "macro_label_p5": mean(mean(v) for v in values["by_label"].values()) if values["by_label"] else "",
                        "per_label_p5": json.dumps({key: mean(v) for key, v in values["by_label"].items()}, sort_keys=True),
                        "latency_median_ms": median(values["latencies"]) if values["latencies"] else "",
                        "latency_p95_ms": percentile95(values["latencies"]),
                        "weights": json.dumps(normalize_weights(weights).as_dict(), sort_keys=True)})
    return per_query_rows, metrics


# Ghi danh sách dict ra CSV UTF-8 BOM; lỗi nếu không có dòng nào.
def write_csv(path, rows):
    if not rows:
        raise ValueError(f"No rows to write: {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


# Điều phối đánh giá truy hồi: nạp gallery, chạy các run, chọn trọng số và ghi báo cáo.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=list(PROFILE_SETTINGS))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--split", choices=["validation", "test"])
    parser.add_argument("--use-selected-weights", action="store_true",
                        help="Include weights selected by a previous full validation run")
    parser.add_argument("--leave-one-out", action="store_true",
                        help="Add ALL4_NO_<feature> runs measuring each group's marginal contribution")
    parser.add_argument("--weight-overrides",
                        help="Extra runs 'NAME:key=value,key=value;...' built from the default weights")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("limit must be positive")
    config = AppConfig.default(args.profile)
    args.split = args.split or ('validation' if config.pca_components else 'test')
    if args.use_selected_weights and args.split != "test":
        parser.error("--use-selected-weights requires --split test")
    repository = Repository(config)
    repository.create_schema()
    bundle = repository.ensure_bundle()
    load_start = perf_counter()
    loaded = repository.load_candidates(bundle)
    load_ms = (perf_counter() - load_start) * 1000
    if len(loaded.candidates) < 500:
        raise SystemExit(f"Evaluation requires at least 500 valid gallery images; got {len(loaded.candidates)}")
    # Evaluation queries stay outside the database; both splits use the source manifest.
    manifest = args.manifest or config.source_manifest_path
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        all_rows = list(csv.DictReader(stream))
    records = archived_gallery_records(config, repository.audit_image_records(), loaded.candidates)
    rows = [row for row in all_rows if row["split"] == args.split]
    validate_query_split(rows, records)
    split_groups = {}
    for row in all_rows:
        split_groups.setdefault(row["group_id"], set()).add(row["split"])
    if any(len(splits) > 1 for splits in split_groups.values()):
        raise ValueError("Manifest contains source groups crossing splits")
    if args.limit:
        rows = rows[:args.limit]
    output = args.output_dir or config.result_directory("evaluation")
    output.mkdir(parents=True, exist_ok=True)
    selected_path = output / "selected_weights.json"
    signature = {"bundle_name": bundle.name, "config_ids": bundle.config_ids,
                 "manifest_sha256": sha256(manifest.read_bytes()).hexdigest(),
                 "gallery_fingerprint_sha256": sha256(repr(repository.gallery_fingerprint(bundle)).encode()).hexdigest()}
    weights = default_weights_for(config.bundle_name)
    runs = {"ALL4_DEFAULT": Weights.from_dict(weights),
            "ALL4_EQUAL": Weights.from_dict({key: 1 for key in weights})}
    # Run chẩn đoán: dùng để đọc đóng góp/độ nhạy, không tham gia chọn trọng số.
    diagnostic = set()
    # Mỗi bộ đặc trưng chạy một mình để thấy đóng góp riêng của nó trên cùng bộ query.
    for key in weights:
        runs[f"ONLY_{key.upper()}"] = Weights.from_dict({name: 1.0 if name == key else 0.0 for name in weights})
    if args.leave_one_out:
        # Bỏ hẳn một nhóm, giữ nguyên trọng số các nhóm còn lại; hiệu số với
        # ALL4_DEFAULT là đóng góp biên của nhóm đó. Không đổi trọng số runtime.
        for key in weights:
            run_id = f"ALL4_NO_{key.upper()}"
            runs[run_id] = Weights.from_dict(
                {name: 0.0 if name == key else value for name, value in weights.items()})
            diagnostic.add(run_id)
    if args.weight_overrides:
        # Quét độ nhạy trọng số, ví dụ "GABOR005:gabor=0.05;GABOR010:gabor=0.10".
        variants = parse_weight_overrides(args.weight_overrides, weights)
        for run_id, variant in variants.items():
            if run_id in runs:
                raise ValueError(f"Tên biến thể trọng số trùng run khác: {run_id}")
            runs[run_id] = variant
            diagnostic.add(run_id)
    if args.split == "validation":
        families = {"COLOR": {"spatial_hsv"}, "SHAPE": {"hog", "rootsift_vlad"}, "TEXTURE": {"gabor"}}
        for name, family in families.items():
            runs[f"ALL4_{name}"] = Weights.from_dict({key: value * (2 if key in family else 1) for key, value in weights.items()})
    if args.use_selected_weights:
        runtime_selection = selected_path
        if not runtime_selection.exists():
            raise ValueError("Run full validation first to select weights")
        selected = json.loads(runtime_selection.read_text(encoding="utf-8"))
        if selected.get("signature") != signature:
            raise ValueError("Selected weights belong to another dataset/configuration; rerun validation")
        runs["E_SELECTED"] = Weights.from_dict(selected["weights"])
    gallery = [r for r in records if r["split"] == "gallery"]
    originals = load_query_originals(config, manifest)
    if manifest != config.source_manifest_path:
        # Query của manifest riêng có thể trỏ tới mask ở bộ nguồn chính; tra thêm
        # nguồn gốc để giữ nguyên hành vi cũ khi dùng --manifest.
        for key, value in load_query_originals(config, config.source_manifest_path).items():
            originals.setdefault(key, value)
    per_query, metrics = evaluate_runs(rows, runs, config, bundle, loaded.candidates,
                                      {r["processed_sha256"] for r in gallery}, {r["original_sha256"] for r in gallery},
                                      originals)
    write_csv(output / f"per_query_results_{args.split}.csv", per_query)
    write_csv(output / f"metrics_{args.split}.csv", metrics)
    if args.split == "validation" and args.limit is None:
        # Run chẩn đoán (ALL4_NO_*, biến thể trọng số) không tham gia chọn trọng số để giữ nguyên quy tắc chọn.
        eligible = [r for r in metrics if r["mean_all_known_p5"] != "" and r["n_failed"] == 0
                    and r["run_id"] not in diagnostic]
        if not eligible:
            raise ValueError("No complete run with known-label queries; weights were not selected")
        best = sorted(eligible, key=lambda r: (-r["mean_all_known_p5"], r["run_id"]))[0]
        selected_path.write_text(json.dumps({"signature": signature, "selected_from": best["run_id"],
            "validation_mean_same_species_p5": best["mean_all_known_p5"], "weights": json.loads(best["weights"]),
            "rule": "max validation mean_all_known_p5; no failed queries; tie by run_id; labels only, not visual judgments"}, indent=2), encoding="utf-8")
        # Only the selected parameters are runtime data; full reports stay outside.
    experiment = {**signature, "split": args.split, "n_queries": len(rows), "candidate_count": len(loaded.candidates),
                  "query_keys": [r["relative_path"] for r in rows],
                  "rejected_candidates": [r.__dict__ for r in loaded.rejected],
                  "preprocess_version": bundle.preprocess_version,
                  "parameters": {k: v.parameters for k, v in bundle.configs.items()},
                  "dimensions": {k: v.dimension for k, v in bundle.configs.items()},
                  "runs": {k: normalize_weights(v).as_dict() for k, v in runs.items()},
                  "platform": platform.platform(), "python": platform.python_version(),
                  "libraries": {k: version(k) for k in ["numpy", "scipy", "scikit-image", "pillow"]},
                  "gallery_load_ms": load_ms,
                  "timing_note": "query read/segmentation-or-verified-cache/preprocess/extract/rank; gallery load separate",
                  "note": "Same-label P@5 is not species probability or visual relevance. Human judgments are still required."}
    (output / f"experiment_{args.split}.json").write_text(json.dumps(experiment, indent=2), encoding="utf-8")
    pairs = sorted({(r["query_key"], r["image_id"]) for r in per_query if r["image_id"] != ""})
    judgments = output / f"judgments_pool_{args.split}.csv"
    if not judgments.exists():
        write_csv(judgments, [{"query_key": key, "image_id": image_id, "shape_grade": "", "color_grade": "", "texture_grade": "", "rater": ""} for key, image_id in pairs])
    print(output / f"metrics_{args.split}.csv")


if __name__ == "__main__":
    main()
