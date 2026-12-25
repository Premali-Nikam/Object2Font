"""FastAPI backend server for Object2Font — AI Object Lettering to Font Generator."""

from __future__ import annotations

import json
import os
import random
import shutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .models import database as db
from .services.character_generator import (
    ALL_CHARSETS,
    char_category,
    extract_material_profile,
    extract_shared_patches,
    fetch_pollinations_material_texture,
    generate_gemini_character,
    generate_huggingface_character,
    generate_local_character,
    generate_pollinations_character,
    safe_char_filename,
)
from .services.font_builder import build_fonts, export_asset_zip
from .services.image_processor import (
    HAS_POTRACE,
    HAS_REMBG,
    process_reference_image,
    regenerate_glyph_artifacts,
)
from .services.sample_factory import ensure_samples
from .services.style_analysis import analyze_references

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
FRONTEND_PUBLIC = PROJECT_ROOT / "frontend" / "public"
FRONTEND_SRC = PROJECT_ROOT / "frontend" / "src"

UPLOADS_DIR = BACKEND_DIR / "uploads"
GENERATED_DIR = BACKEND_DIR / "generated"
EXPORTS_DIR = BACKEND_DIR / "exports"
SAMPLES_DIR = BACKEND_DIR / "samples"

for d in (UPLOADS_DIR, GENERATED_DIR, EXPORTS_DIR, SAMPLES_DIR):
    d.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Object2Font API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    samples = ensure_samples(SAMPLES_DIR)
    # Seed one inspiring starter project on first boot so the dashboard feels alive immediately
    if len(db.list_projects()) == 0 and samples:
        try:
            daisy = samples[0]
            prj = db.create_project(
                name="Daisy Meadow",
                description="Starter botanical alphabet crafted from white daisies and golden centers.",
                output_mode="both",
                generation_mode="local",
            )
            _attach_sample_to_project(prj["id"], daisy)
            _run_project_analysis(prj["id"])
        except Exception:
            pass


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _get_gemini_key() -> str:
    return db.get_setting("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")


RETIRED_GEMINI_MODELS = {
    "gemini-2.0-flash-exp-image-generation",
    "gemini-2.0-flash-preview-image-generation",
    "gemini-2.5-flash-image-preview",
    "gemini-3.1-flash-image-preview",
}
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash-image"


def _get_gemini_model() -> str:
    saved = (db.get_setting("gemini_model", DEFAULT_GEMINI_MODEL) or "").strip()
    if not saved or saved in RETIRED_GEMINI_MODELS:
        return DEFAULT_GEMINI_MODEL
    return saved


def _get_hf_token() -> str:
    return db.get_setting("hf_token", "") or os.environ.get("HF_TOKEN", "")


def _get_hf_model() -> str:
    return (db.get_setting("hf_model", "black-forest-labs/FLUX.1-schnell") or "").strip() or "black-forest-labs/FLUX.1-schnell"


def _get_pollinations_key() -> str:
    return db.get_setting("pollinations_api_key", "") or os.environ.get("POLLINATIONS_API_KEY", "")


def _get_pollinations_model() -> str:
    return (db.get_setting("pollinations_model", "flux") or "").strip() or "flux"


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}{'*' * (len(key) - 8)}{key[-4:]}"


def _project_dirs(project_id: str) -> tuple[Path, Path, Path]:
    up = UPLOADS_DIR / project_id
    gen = GENERATED_DIR / project_id
    exp = EXPORTS_DIR / project_id
    for d in (up, gen, exp):
        d.mkdir(parents=True, exist_ok=True)
    return up, gen, exp


def _glyph_paths(project_id: str, char: str) -> tuple[Path, Path, Path, Path]:
    _, gen, _ = _project_dirs(project_id)
    stem = safe_char_filename(char)
    raw_p = gen / f"{stem}_raw.png"
    img_p = gen / f"{stem}.png"
    mask_p = gen / f"{stem}_mask.png"
    svg_p = gen / f"{stem}.svg"
    return raw_p, img_p, mask_p, svg_p


def _attach_sample_to_project(project_id: str, sample: dict[str, Any]) -> dict[str, Any]:
    up, _, _ = _project_dirs(project_id)
    rid_token = db.new_id("ref")
    orig = up / f"{rid_token}_orig.png"
    proc = up / f"{rid_token}_proc.png"
    shutil.copy2(sample["path"], orig)
    process_reference_image(orig, proc, remove_bg=True, bg_tolerance=36)
    return db.add_reference(
        project_id=project_id,
        char_label=sample["char"],
        original_path=str(orig),
        processed_path=str(proc),
        remove_bg=True,
        bg_tolerance=36,
        is_primary=True,
    )


def _run_project_analysis(project_id: str) -> dict[str, Any]:
    refs = db.get_project_references(project_id)
    paths = [r["processed_path"] for r in refs if Path(r["processed_path"]).exists()]
    style = analyze_references(paths)
    db.update_project(project_id, style=style, material_label=style.get("material_label", ""))
    return style


def _decorate_project(project: dict[str, Any]) -> dict[str, Any]:
    pid = project["id"]
    for ref in project.get("references", []):
        ref["image_url"] = f"/api/references/{ref['id']}/image?kind=processed&t={hash(ref['created_at']) & 0xFFFF}"
        ref["original_url"] = f"/api/references/{ref['id']}/image?kind=original"
    for g in project.get("glyphs", []):
        ch_q = g["char"]
        from urllib.parse import quote

        enc = quote(ch_q, safe="")
        v = hash(g["updated_at"]) & 0xFFFF
        g["image_url"] = f"/api/projects/{pid}/glyphs/asset?char={enc}&kind=image&v={v}" if g["image_path"] else ""
        g["mask_url"] = f"/api/projects/{pid}/glyphs/asset?char={enc}&kind=mask&v={v}" if g["mask_path"] else ""
        g["svg_url"] = f"/api/projects/{pid}/glyphs/asset?char={enc}&kind=svg&v={v}" if g["svg_path"] else ""
    fv = project.get("font_version", 0)
    project["font_urls"] = {
        "ttf": f"/api/projects/{pid}/font/ttf?v={fv}" if fv > 0 else "",
        "otf": f"/api/projects/{pid}/font/otf?v={fv}" if fv > 0 else "",
    }
    return project


# ─── Schemas ──────────────────────────────────────────────────────────────────

class SettingsPayload(BaseModel):
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    hf_token: str | None = None
    hf_model: str | None = None
    pollinations_api_key: str | None = None
    pollinations_model: str | None = None


class CreateProjectPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = ""
    output_mode: str = "both"
    generation_mode: str = "local"
    sample_id: str | None = None


class UpdateProjectPayload(BaseModel):
    name: str | None = None
    description: str | None = None
    output_mode: str | None = None
    generation_mode: str | None = None
    settings: dict[str, Any] | None = None


class SampleRefPayload(BaseModel):
    sample_id: str
    char_label: str | None = None


class UpdateReferencePayload(BaseModel):
    char_label: str | None = None
    remove_bg: bool | None = None
    bg_tolerance: int | None = None
    is_primary: bool | None = None


class GeneratePayload(BaseModel):
    charset: str = "core"
    chars: list[str] | None = None
    mode: str | None = None
    overwrite: bool = True


class RegenGlyphPayload(BaseModel):
    char: str
    mode: str | None = None


class UpdateGlyphPayload(BaseModel):
    char: str
    approved: bool | None = None
    transform: dict[str, Any] | None = None


# ─── Health & Settings ────────────────────────────────────────────────────────

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "app": "Object2Font",
        "has_rembg": HAS_REMBG,
        "has_potrace": HAS_POTRACE,
        "has_gemini_key": bool(_get_gemini_key()),
        "gemini_model": _get_gemini_model(),
        "has_hf_token": bool(_get_hf_token()),
        "hf_model": _get_hf_model(),
        "has_pollinations_key": bool(_get_pollinations_key()),
        "pollinations_model": _get_pollinations_model(),
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    key = _get_gemini_key()
    hf = _get_hf_token()
    pol = _get_pollinations_key()
    return {
        "has_gemini_key": bool(key),
        "gemini_key_masked": _mask_key(key),
        "gemini_model": _get_gemini_model(),
        "has_hf_token": bool(hf),
        "hf_token_masked": _mask_key(hf),
        "hf_model": _get_hf_model(),
        "has_pollinations_key": bool(pol),
        "pollinations_key_masked": _mask_key(pol),
        "pollinations_model": _get_pollinations_model(),
        "has_rembg": HAS_REMBG,
        "has_potrace": HAS_POTRACE,
    }


@app.post("/api/settings")
def save_settings(payload: SettingsPayload) -> dict[str, Any]:
    if payload.gemini_api_key is not None:
        db.set_setting("gemini_api_key", payload.gemini_api_key.strip())
    if payload.gemini_model is not None and payload.gemini_model.strip():
        db.set_setting("gemini_model", payload.gemini_model.strip())
    if payload.hf_token is not None:
        db.set_setting("hf_token", payload.hf_token.strip())
    if payload.hf_model is not None and payload.hf_model.strip():
        db.set_setting("hf_model", payload.hf_model.strip())
    if payload.pollinations_api_key is not None:
        db.set_setting("pollinations_api_key", payload.pollinations_api_key.strip())
    if payload.pollinations_model is not None and payload.pollinations_model.strip():
        db.set_setting("pollinations_model", payload.pollinations_model.strip())
    return get_settings()


# ─── Built-in Demo Samples ────────────────────────────────────────────────────

@app.get("/api/samples")
def list_samples() -> list[dict[str, Any]]:
    samples = ensure_samples(SAMPLES_DIR)
    return [
        {
            "id": s["id"],
            "name": s["name"],
            "char": s["char"],
            "material": s["material"],
            "description": s["description"],
            "accent": s["accent"],
            "image_url": f"/api/samples/{s['id']}/image",
        }
        for s in samples
    ]


@app.get("/api/samples/{sample_id}/image")
def get_sample_image(sample_id: str) -> FileResponse:
    samples = {s["id"]: s for s in ensure_samples(SAMPLES_DIR)}
    if sample_id not in samples:
        raise HTTPException(status_code=404, detail="Sample not found")
    return FileResponse(samples[sample_id]["path"], media_type="image/png")


# ─── Projects ─────────────────────────────────────────────────────────────────

@app.get("/api/projects")
def list_projects() -> list[dict[str, Any]]:
    items = db.list_projects()
    for p in items:
        p["preview_url"] = f"/api/references/{p['primary_ref_id']}/image?kind=processed" if p.get("primary_ref_id") else ""
    return items


@app.post("/api/projects")
def create_project(payload: CreateProjectPayload) -> dict[str, Any]:
    prj = db.create_project(
        name=payload.name,
        description=payload.description,
        output_mode=payload.output_mode,
        generation_mode=payload.generation_mode,
    )
    if payload.sample_id:
        samples = {s["id"]: s for s in ensure_samples(SAMPLES_DIR)}
        if payload.sample_id in samples:
            _attach_sample_to_project(prj["id"], samples[payload.sample_id])
            _run_project_analysis(prj["id"])
    full = db.get_project(prj["id"])
    return _decorate_project(full or prj)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    return _decorate_project(prj)


@app.patch("/api/projects/{project_id}")
def update_project(project_id: str, payload: UpdateProjectPayload) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    fields: dict[str, Any] = {}
    if payload.name is not None:
        fields["name"] = payload.name.strip() or prj["name"]
    if payload.description is not None:
        fields["description"] = payload.description.strip()
    if payload.output_mode is not None:
        fields["output_mode"] = payload.output_mode
    if payload.generation_mode is not None:
        fields["generation_mode"] = payload.generation_mode
    if payload.settings is not None:
        merged = {**(prj.get("settings") or {}), **payload.settings}
        fields["settings"] = merged
    updated = db.update_project(project_id, **fields)
    return _decorate_project(updated or prj)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict[str, Any]:
    ok = db.delete_project(project_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Project not found")
    for folder in (UPLOADS_DIR / project_id, GENERATED_DIR / project_id, EXPORTS_DIR / project_id):
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
    return {"deleted": True, "id": project_id}


# ─── Reference Letters ────────────────────────────────────────────────────────

@app.post("/api/projects/{project_id}/references")
async def upload_reference(
    project_id: str,
    file: UploadFile = File(...),
    char_label: str = Form("A"),
    remove_bg: bool = Form(True),
    bg_tolerance: int = Form(38),
    is_primary: bool = Form(False),
) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    up, _, _ = _project_dirs(project_id)
    token = db.new_id("ref")
    ext = Path(file.filename or "upload.png").suffix.lower() or ".png"
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        ext = ".png"
    orig_path = up / f"{token}_orig{ext}"
    proc_path = up / f"{token}_proc.png"

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    orig_path.write_bytes(data)

    process_reference_image(orig_path, proc_path, remove_bg=remove_bg, bg_tolerance=bg_tolerance)
    ref = db.add_reference(
        project_id=project_id,
        char_label=(char_label or "A").strip()[:1].upper() or "A",
        original_path=str(orig_path),
        processed_path=str(proc_path),
        remove_bg=remove_bg,
        bg_tolerance=bg_tolerance,
        is_primary=is_primary,
    )
    style = _run_project_analysis(project_id)
    ref["image_url"] = f"/api/references/{ref['id']}/image?kind=processed"
    return {"reference": ref, "style": style}


@app.post("/api/projects/{project_id}/references/from-sample")
def add_reference_from_sample(project_id: str, payload: SampleRefPayload) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    samples = {s["id"]: s for s in ensure_samples(SAMPLES_DIR)}
    if payload.sample_id not in samples:
        raise HTTPException(status_code=404, detail="Sample not found")
    sample = dict(samples[payload.sample_id])
    if payload.char_label:
        sample["char"] = payload.char_label[:1].upper()
    ref = _attach_sample_to_project(project_id, sample)
    style = _run_project_analysis(project_id)
    ref["image_url"] = f"/api/references/{ref['id']}/image?kind=processed"
    return {"reference": ref, "style": style}


@app.patch("/api/projects/{project_id}/references/{ref_id}")
def update_reference(project_id: str, ref_id: str, payload: UpdateReferencePayload) -> dict[str, Any]:
    ref = db.get_reference(ref_id)
    if not ref or ref["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Reference letter not found")

    new_rm = payload.remove_bg if payload.remove_bg is not None else ref["remove_bg"]
    new_tol = payload.bg_tolerance if payload.bg_tolerance is not None else ref["bg_tolerance"]

    if new_rm != ref["remove_bg"] or new_tol != ref["bg_tolerance"]:
        process_reference_image(
            ref["original_path"],
            ref["processed_path"],
            remove_bg=new_rm,
            bg_tolerance=new_tol,
        )

    fields: dict[str, Any] = {"remove_bg": new_rm, "bg_tolerance": new_tol}
    if payload.char_label is not None:
        fields["char_label"] = payload.char_label.strip()[:1].upper() or ref["char_label"]
    if payload.is_primary is not None:
        fields["is_primary"] = payload.is_primary

    updated = db.update_reference(ref_id, **fields)
    style = _run_project_analysis(project_id)
    if updated:
        updated["image_url"] = f"/api/references/{ref_id}/image?kind=processed&t={random.randint(1, 99999)}"
    return {"reference": updated, "style": style}


@app.delete("/api/projects/{project_id}/references/{ref_id}")
def delete_reference(project_id: str, ref_id: str) -> dict[str, Any]:
    ref = db.get_reference(ref_id)
    if not ref or ref["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Reference not found")
    removed = db.delete_reference(ref_id)
    if removed:
        for p in (removed["original_path"], removed["processed_path"]):
            fp = Path(p)
            if fp.exists():
                fp.unlink(missing_ok=True)
    style = _run_project_analysis(project_id)
    return {"deleted": True, "style": style}


@app.get("/api/references/{ref_id}/image")
def get_reference_image(ref_id: str, kind: str = Query("processed")) -> FileResponse:
    ref = db.get_reference(ref_id)
    if not ref:
        raise HTTPException(status_code=404, detail="Reference not found")
    path = ref["original_path"] if kind == "original" else ref["processed_path"]
    if not Path(path).exists():
        raise HTTPException(status_code=404, detail="Image file missing")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


# ─── Style Analysis ───────────────────────────────────────────────────────────

@app.post("/api/projects/{project_id}/analyze")
def analyze_project(project_id: str) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    if not prj.get("references"):
        raise HTTPException(status_code=400, detail="Upload at least one sample letter first.")
    style = _run_project_analysis(project_id)
    return {"style": style}


# ─── Character Generation ─────────────────────────────────────────────────────

@app.post("/api/projects/{project_id}/generate")
def generate_characters(project_id: str, payload: GeneratePayload) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    refs = prj.get("references") or []
    if not refs:
        raise HTTPException(status_code=400, detail="Please upload at least one sample letter first.")

    ref_paths = [r["processed_path"] for r in refs if Path(r["processed_path"]).exists()]
    if not ref_paths:
        raise HTTPException(status_code=400, detail="No processed reference images available.")

    # Ensure style analysis exists
    style = prj.get("style") or {}
    if not style.get("metrics"):
        style = _run_project_analysis(project_id)

    settings = prj.get("settings") or {}
    mode = payload.mode or prj.get("generation_mode") or "local"

    if payload.chars:
        target_chars = [c for c in payload.chars if len(c) == 1]
    else:
        target_chars = ALL_CHARSETS.get(payload.charset, ALL_CHARSETS["core"])

    existing_map = {g["char"]: g for g in prj.get("glyphs", [])}
    cached_patches = extract_shared_patches(ref_paths) if mode == "local" else None
    api_key = _get_gemini_key()
    model = _get_gemini_model()
    hf_token = _get_hf_token()
    hf_model = _get_hf_model()
    pol_key = _get_pollinations_key()
    pol_model = _get_pollinations_model()
    project_seed = (abs(hash(project_id)) % 900000) + 100

    # For Pollinations.ai, fetch ONE rich AI material texture per batch (fast, rate-limit safe, 100% readable glyphs!)
    pol_profile = None
    pol_tex_path = None
    if mode == "pollinations":
        _, gen_dir, _ = _project_dirs(project_id)
        pol_tex_path = gen_dir / "_pol_material.png"
        try:
            fetch_pollinations_material_texture(
                style=style,
                model=pol_model,
                api_key=pol_key,
                seed=project_seed,
                out_path=pol_tex_path,
            )
            pol_profile = extract_material_profile([pol_tex_path])
        except Exception as exc:
            return {
                "generated_count": 0,
                "generated_chars": [],
                "errors": [{"char": "POLLINATIONS", "error": str(exc)}],
                "mode": mode,
                "font": None,
                "project": _decorate_project(prj),
            }

    generated: list[str] = []
    errors: list[dict[str, str]] = []

    for ch in target_chars:
        if not payload.overwrite and ch in existing_map and existing_map[ch]["status"] == "ready":
            continue
        raw_p, img_p, mask_p, svg_p = _glyph_paths(project_id, ch)
        try:
            if mode == "ai":
                res = generate_gemini_character(
                    char=ch,
                    ref_paths=ref_paths,
                    out_image_path=img_p,
                    out_mask_path=mask_p,
                    out_svg_path=svg_p,
                    api_key=api_key,
                    model=model,
                    style=style,
                    settings=settings,
                )
            elif mode == "pollinations":
                res = generate_pollinations_character(
                    char=ch,
                    out_image_path=img_p,
                    out_mask_path=mask_p,
                    out_svg_path=svg_p,
                    style=style,
                    settings=settings,
                    model=pol_model,
                    api_key=pol_key,
                    seed=project_seed,
                    cached_texture_path=pol_tex_path,
                    cached_profile=pol_profile,
                )
            elif mode == "huggingface":
                res = generate_huggingface_character(
                    char=ch,
                    out_image_path=img_p,
                    out_mask_path=mask_p,
                    out_svg_path=svg_p,
                    api_key=hf_token,
                    model=hf_model,
                    style=style,
                    settings=settings,
                    seed=project_seed,
                )
            else:
                res = generate_local_character(
                    char=ch,
                    ref_paths=ref_paths,
                    out_image_path=img_p,
                    out_mask_path=mask_p,
                    out_svg_path=svg_p,
                    style=style,
                    settings=settings,
                    cached_patches=cached_patches,
                )
            # Save clean un-transformed copy for non-destructive editing
            shutil.copy2(img_p, raw_p)
            db.upsert_glyph(
                project_id=project_id,
                char=ch,
                category=res["category"],
                image_path=res["image_path"],
                mask_path=res["mask_path"],
                svg_path=res["svg_path"],
                status="ready",
                approved=True,
                source=res["source"],
                transform={
                    "scale": 1.0,
                    "offset_x": 0.0,
                    "offset_y": 0.0,
                    "rotation": 0.0,
                    "brightness": 1.0,
                    "contrast": 1.0,
                    "threshold": int(settings.get("vector_threshold", 128)),
                    "smoothing": float(settings.get("vector_smoothing", 2.0)),
                    "invert": False,
                },
            )
            generated.append(ch)
        except Exception as exc:
            errors.append({"char": ch, "error": str(exc)})
            if mode in {"ai", "pollinations", "huggingface"} and len(generated) == 0:
                # Fail fast if cloud provider key/quota/rate-limit rejects immediately
                break

    # Automatically rebuild TTF/OTF whenever characters are generated
    font_info = None
    if generated:
        refreshed = db.get_project(project_id)
        if refreshed:
            _, _, exp = _project_dirs(project_id)
            try:
                font_info = build_fonts(refreshed, refreshed["glyphs"], exp)
                db.bump_font_version(project_id)
            except Exception as exc:
                errors.append({"char": "FONT", "error": str(exc)})

    updated_project = _decorate_project(db.get_project(project_id) or prj)
    return {
        "generated_count": len(generated),
        "generated_chars": generated,
        "errors": errors,
        "mode": mode,
        "font": font_info,
        "project": updated_project,
    }


@app.post("/api/projects/{project_id}/glyphs/regenerate")
def regenerate_single_glyph(project_id: str, payload: RegenGlyphPayload) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    ch = payload.char[:1]
    if not ch:
        raise HTTPException(status_code=400, detail="Missing character")

    refs = prj.get("references") or []
    ref_paths = [r["processed_path"] for r in refs if Path(r["processed_path"]).exists()]
    if not ref_paths:
        raise HTTPException(status_code=400, detail="No reference images uploaded.")

    style = prj.get("style") or {}
    settings = prj.get("settings") or {}
    mode = payload.mode or prj.get("generation_mode") or "local"
    raw_p, img_p, mask_p, svg_p = _glyph_paths(project_id, ch)

    if mode == "ai":
        res = generate_gemini_character(
            char=ch,
            ref_paths=ref_paths,
            out_image_path=img_p,
            out_mask_path=mask_p,
            out_svg_path=svg_p,
            api_key=_get_gemini_key(),
            model=_get_gemini_model(),
            style=style,
            settings=settings,
        )
    elif mode == "pollinations":
        res = generate_pollinations_character(
            char=ch,
            out_image_path=img_p,
            out_mask_path=mask_p,
            out_svg_path=svg_p,
            style=style,
            settings=settings,
            model=_get_pollinations_model(),
            api_key=_get_pollinations_key(),
            seed=random.randint(1, 999999),
        )
    elif mode == "huggingface":
        res = generate_huggingface_character(
            char=ch,
            out_image_path=img_p,
            out_mask_path=mask_p,
            out_svg_path=svg_p,
            api_key=_get_hf_token(),
            model=_get_hf_model(),
            style=style,
            settings=settings,
            seed=random.randint(1, 999999),
        )
    else:
        res = generate_local_character(
            char=ch,
            ref_paths=ref_paths,
            out_image_path=img_p,
            out_mask_path=mask_p,
            out_svg_path=svg_p,
            style=style,
            settings=settings,
            variation_seed=random.randint(1, 999999),
        )
    shutil.copy2(img_p, raw_p)
    db.upsert_glyph(
        project_id=project_id,
        char=ch,
        category=res["category"],
        image_path=res["image_path"],
        mask_path=res["mask_path"],
        svg_path=res["svg_path"],
        status="ready",
        approved=True,
        source=res["source"],
    )
    return {"project": _decorate_project(db.get_project(project_id) or prj), "char": ch}


@app.post("/api/projects/{project_id}/glyphs/upload")
async def upload_custom_glyph(
    project_id: str,
    char: str = Form(...),
    remove_bg: bool = Form(True),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    ch = char[:1]
    if not ch:
        raise HTTPException(status_code=400, detail="Missing character")

    raw_p, img_p, mask_p, svg_p = _glyph_paths(project_id, ch)
    tmp_p = raw_p.with_suffix(".upload.tmp")
    data = await file.read()
    tmp_p.write_bytes(data)
    process_reference_image(tmp_p, raw_p, remove_bg=remove_bg, bg_tolerance=36, canvas_size=512)
    tmp_p.unlink(missing_ok=True)

    tf = {
        "scale": 1.0,
        "offset_x": 0.0,
        "offset_y": 0.0,
        "rotation": 0.0,
        "brightness": 1.0,
        "contrast": 1.0,
        "threshold": 128,
        "smoothing": 2.0,
        "invert": False,
    }
    regenerate_glyph_artifacts(img_p, mask_p, svg_p, tf, source_image_path=raw_p)
    db.upsert_glyph(
        project_id=project_id,
        char=ch,
        category=char_category(ch),
        image_path=str(img_p),
        mask_path=str(mask_p),
        svg_path=str(svg_p),
        status="ready",
        approved=True,
        source="upload",
        transform=tf,
    )
    return {"project": _decorate_project(db.get_project(project_id) or prj), "char": ch}


@app.patch("/api/projects/{project_id}/glyphs")
def edit_glyph(project_id: str, payload: UpdateGlyphPayload) -> dict[str, Any]:
    g = db.get_glyph(project_id, payload.char)
    if not g:
        raise HTTPException(status_code=404, detail="Glyph not found")

    raw_p, img_p, mask_p, svg_p = _glyph_paths(project_id, payload.char)
    new_tf = dict(g["transform"])
    if payload.transform:
        new_tf.update(payload.transform)
        source_p = raw_p if raw_p.exists() else img_p
        if source_p.exists():
            regenerate_glyph_artifacts(img_p, mask_p, svg_p, new_tf, source_image_path=source_p)

    approved = payload.approved if payload.approved is not None else g["approved"]
    db.upsert_glyph(
        project_id=project_id,
        char=payload.char,
        category=g["category"],
        image_path=str(img_p),
        mask_path=str(mask_p),
        svg_path=str(svg_p),
        status=g["status"],
        approved=approved,
        source=g["source"],
        transform=new_tf,
    )
    return {"project": _decorate_project(db.get_project(project_id) or {})}


@app.get("/api/projects/{project_id}/glyphs/asset")
def get_glyph_asset(project_id: str, char: str = Query(...), kind: str = Query("image")) -> FileResponse:
    g = db.get_glyph(project_id, char)
    if not g:
        raise HTTPException(status_code=404, detail="Glyph not found")
    if kind == "svg":
        p, mime = g["svg_path"], "image/svg+xml"
    elif kind == "mask":
        p, mime = g["mask_path"], "image/png"
    else:
        p, mime = g["image_path"], "image/png"
    if not p or not Path(p).exists():
        raise HTTPException(status_code=404, detail="Asset missing")
    return FileResponse(p, media_type=mime, headers={"Cache-Control": "no-store"})


# ─── Font Construction & Exports ──────────────────────────────────────────────

@app.post("/api/projects/{project_id}/build-font")
def compile_project_font(project_id: str) -> dict[str, Any]:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    glyphs = db.get_project_glyphs(project_id, approved_only=True)
    if not glyphs:
        raise HTTPException(status_code=400, detail="Generate and approve at least one character first.")
    _, _, exp = _project_dirs(project_id)
    info = build_fonts(prj, glyphs, exp)
    fv = db.bump_font_version(project_id)
    updated = _decorate_project(db.get_project(project_id) or prj)
    return {"font": info, "font_version": fv, "project": updated}


@app.get("/api/projects/{project_id}/font/{fmt}")
def serve_font(project_id: str, fmt: str, download: int = Query(0)) -> FileResponse:
    fmt = fmt.lower()
    if fmt not in {"ttf", "otf"}:
        raise HTTPException(status_code=400, detail="Format must be ttf or otf")
    _, _, exp = _project_dirs(project_id)
    files = sorted(exp.glob(f"*.{fmt}"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        prj = db.get_project(project_id)
        if not prj:
            raise HTTPException(status_code=404, detail="Project not found")
        glyphs = db.get_project_glyphs(project_id, approved_only=True)
        if not glyphs:
            raise HTTPException(status_code=404, detail="No compiled font yet")
        build_fonts(prj, glyphs, exp)
        files = sorted(exp.glob(f"*.{fmt}"), key=lambda p: p.stat().st_mtime, reverse=True)
    target = files[0]
    mime = "font/ttf" if fmt == "ttf" else "font/otf"
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
    return FileResponse(str(target), media_type=mime, headers=headers)


@app.get("/api/projects/{project_id}/export/{kind}")
def export_project_asset(project_id: str, kind: str) -> Response:
    prj = db.get_project(project_id)
    if not prj:
        raise HTTPException(status_code=404, detail="Project not found")
    _, _, exp = _project_dirs(project_id)
    glyphs = db.get_project_glyphs(project_id, approved_only=True)

    kind = kind.lower()
    if kind in {"ttf", "otf"}:
        return serve_font(project_id, kind, download=1)
    if kind in {"png", "svg"}:
        if not glyphs:
            raise HTTPException(status_code=400, detail="No approved characters to export.")
        zip_path = exp / f"{prj['id']}_{kind}_pack.zip"
        export_asset_zip(prj, glyphs, kind, zip_path)
        slug = "".join(c for c in prj["name"] if c.isalnum() or c in "-_") or "Object2Font"
        return FileResponse(
            str(zip_path),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{slug}_{kind}_pack.zip"'},
        )
    if kind == "json":
        payload = json.dumps(prj, indent=2)
        slug = "".join(c for c in prj["name"] if c.isalnum() or c in "-_") or "Object2Font"
        return Response(
            content=payload,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{slug}_project.json"'},
        )
    raise HTTPException(status_code=400, detail="Unsupported export kind")


# ─── Frontend Static Serving ──────────────────────────────────────────────────

if FRONTEND_SRC.exists():
    app.mount("/src", StaticFiles(directory=str(FRONTEND_SRC)), name="frontend-src")
if FRONTEND_PUBLIC.exists():
    app.mount("/public", StaticFiles(directory=str(FRONTEND_PUBLIC)), name="frontend-public")


@app.get("/")
def serve_index() -> FileResponse:
    index_path = FRONTEND_PUBLIC / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found")
    return FileResponse(str(index_path), media_type="text/html")


@app.get("/{full_path:path}")
def spa_fallback(full_path: str) -> Response:
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found")
    candidate = FRONTEND_PUBLIC / full_path
    if candidate.is_file():
        return FileResponse(str(candidate))
    index_path = FRONTEND_PUBLIC / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path), media_type="text/html")
    return JSONResponse({"detail": "Not found"}, status_code=404)
