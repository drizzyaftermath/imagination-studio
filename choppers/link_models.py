#!/usr/bin/env python3
"""Ours (Choppers): lets Imagination Studio reuse models that are already on the volume instead of downloading them again.

The studio's installer looks for each model at one place under its models folder (SPARK_MODELS, here
/workspace/imagination/models/<folder>/<file>) and skips a download when the file is there. Before the installer and
the studio start, this links every file the installer would fetch that already exists in the shared folders (the
Choppers models /workspace/models, Choppers' ComfyUI models and FreeField's /workspace/freefield/models, any subfolder)
into that place. The list of files is read from the studio's own code (app/discover.py: the installer's `fetch` lines
and the Library workflows' models), so it follows upstream when we sync. Only exact file names are linked (and only
model weights, not small config files), nothing is copied or moved, and removing a link never touches the original.

Sharing back: a model the studio downloaded itself into a ComfyUI-style folder (diffusion_models, text_encoders,
vae, loras, ...) is moved into the shared folder, /workspace/models/<that folder>/<file> (the Choppers models folder,
which FreeField also links from), and a link is left where the studio looks for it. Same volume, so the move is an
instant rename. So Choppers' ComfyUI and FreeField use it too, and nothing is downloaded twice. Never overwrites: a
file already there with that name stays, and the studio's copy is listed as a duplicate below. Only at start, before
the studio runs (and right after its installer). IMAGINATION_SHARE_MODELS=0 turns it off.

Duplicates: a file the studio downloaded itself that is also in a shared folder (same name and size, like the
Choppers image's dedupe_models.sh) wastes space. Each start replaces it with a link to the shared copy, after checking
that this volume really holds links (where it doesn't, nothing is replaced and they're only listed in
/workspace/imagination/duplicates.txt). IMAGINATION_DEDUPE=0 on the Pod only lists them.

  link_models.py            link, share, and replace duplicates with links (the Pod runs this at start)
  link_models.py --dedupe   the same, also when IMAGINATION_DEDUPE=0

  IMAGINATION_SHARED_MODELS  folders to look in, separated by ":"
                             (default /workspace/models:/workspace/ComfyUI/models:/workspace/freefield/models)
  IMAGINATION_SHARE_TO       where the studio's own downloads are moved to be shared (default /workspace/models)
  IMAGINATION_SHARE_MODELS=0 don't move the studio's downloads into the shared folder
  IMAGINATION_LINK_MODELS=0  turns all of this off
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("IMAGINATION_ROOT", "/opt/imagination"))
DATA = Path(os.environ.get("IMAGINATION_DATA", "/workspace/imagination"))
MODELS = Path(os.environ.get("SPARK_MODELS", str(DATA / "models")))
SHARED = os.environ.get("IMAGINATION_SHARED_MODELS",
                        "/workspace/models:/workspace/ComfyUI/models:/workspace/freefield/models")
SHARE_TO = Path(os.environ.get("IMAGINATION_SHARE_TO", "/workspace/models"))
# ComfyUI's model folder names: a file in one of these is one Choppers' ComfyUI and FreeField can load from SHARE_TO
COMFY_DIRS = {"diffusion_models", "text_encoders", "vae", "loras", "checkpoints", "clip", "clip_vision", "unet",
              "latent_upscale_models", "upscale_models", "audio_encoders", "model_patches", "controlnet", "sam3"}
WEIGHTS = (".safetensors", ".gguf", ".pt", ".pth", ".bin", ".ckpt", ".onnx")


def wanted() -> dict[str, set[Path]]:
    """file name -> where under MODELS the studio expects it (read from the studio's own app/discover.py)."""
    sys.path.insert(0, str(ROOT / "app"))
    try:
        import discover  # upstream's: stdlib only at import
        fetches = discover.spark_fetches()
        workflows = discover.workflow_models()
    except Exception as e:  # upstream changed shape: link nothing, the installer downloads as usual
        print(f"Shared models: can't read the studio's model list ({e}); nothing linked.", flush=True)
        return {}
    out: dict[str, set[Path]] = {}
    for _repo, folder, file in fetches:
        rel = Path(folder) / file
        if rel.name.endswith(WEIGHTS):
            out.setdefault(rel.name, set()).add(rel)
    for folder, name, _sha in workflows:
        rel = Path("Workflows-Comfy") / folder / name
        if name.endswith(WEIGHTS):
            out.setdefault(name, set()).add(rel)
    return out


def find(names: set[str], roots: list[Path], skip: Path) -> dict[str, list[Path]]:
    """Where each wanted file already is (real files, followed through links, never inside our own folder)."""
    found: dict[str, list[Path]] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for d, dirs, files in os.walk(root, followlinks=True):
            try:
                if Path(d).resolve().is_relative_to(skip):
                    dirs[:] = []
                    continue
            except OSError:
                continue
            for f in files:
                if f in names:
                    p = Path(d) / f
                    try:
                        if p.is_file() and p.stat().st_size > 0 and not p.resolve().is_relative_to(skip):
                            found.setdefault(f, []).append(p)
                    except OSError:
                        pass
    return found


def duplicates(found: dict[str, list[Path]]) -> list[tuple[Path, Path]]:
    """The studio's own downloaded files that also sit in a shared folder with the same name and size."""
    out = []
    if not MODELS.is_dir():
        return out
    for f in sorted(MODELS.rglob("*")):
        if f.is_symlink() or not f.is_file() or f.name not in found:
            continue
        size = f.stat().st_size
        twin = next((p for p in found[f.name] if p.stat().st_size == size and not p.samefile(f)), None)
        if twin:
            out.append((f, twin))
    return out


def share(found: dict[str, list[Path]]) -> None:
    """Move the studio's own downloads in ComfyUI folders into SHARE_TO and leave links (see the top of this file)."""
    if os.environ.get("IMAGINATION_SHARE_MODELS", "1") == "0" or not MODELS.is_dir():
        return
    moved = gb = 0
    for f in sorted(MODELS.rglob("*")):
        try:
            if f.is_symlink() or not f.is_file() or not f.name.endswith(WEIGHTS) or f.parent.name not in COMFY_DIRS:
                continue
            dst = SHARE_TO / f.parent.name / f.name
            if dst.exists() or dst.is_symlink():
                continue                          # already shared (or a different file of that name): not ours to touch
            dst.parent.mkdir(parents=True, exist_ok=True)
            if f.stat().st_dev != dst.parent.stat().st_dev:
                continue                          # another disk: a move would be a slow copy
            size = f.stat().st_size
            # the link first, under a temporary name: on a volume that refuses links (RunPod global volumes) this
            # fails before anything moved, so the studio keeps its file and doesn't download it again
            tmp = f.with_name(f".{f.name}.share-link")
            tmp.unlink(missing_ok=True)
            tmp.symlink_to(dst)
            if not tmp.is_symlink():          # some volumes "make" a link as an empty file: move nothing
                tmp.unlink()
                raise OSError("this volume can't hold links")
            try:
                os.rename(f, dst)                 # never replaces: dst was checked just above
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
            os.replace(tmp, f)
            found.setdefault(f.name, []).append(dst)
            moved += 1
            gb += size / 1e9
            print(f"  shared: {f.relative_to(MODELS)} -> {dst}", flush=True)
        except OSError as e:
            print(f"  couldn't share {f}: {e}", flush=True)
    if moved:
        print(f"Shared {moved} of the studio's own file(s), {gb:.1f} GB, in {SHARE_TO} for Choppers and FreeField.",
              flush=True)


def drop_empty() -> None:
    """Delete empty (0-byte) regular weight files under MODELS: no real model is empty, and the studio's models page
    would count one as installed (its installer sees it as missing). Links are never touched, working or not: a link
    itself can show as 0 bytes."""
    if not MODELS.is_dir():
        return
    for f in sorted(MODELS.rglob("*")):
        try:
            if f.name.endswith(WEIGHTS) and not f.is_symlink() and f.is_file() and f.stat().st_size == 0:
                f.unlink()
                print(f"  removed an empty file: {f.relative_to(MODELS)}", flush=True)
        except OSError as e:
            print(f"  couldn't remove the empty file {f}: {e}", flush=True)


def links_work(where: Path) -> bool:
    """True if a link made here is a real link that leads to its file (some volumes refuse links or turn them into
    empty files)."""
    probe = where / f".link-probe-{os.getpid()}"
    target = probe.with_name(probe.name + ".file")
    try:
        where.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"ok")
        probe.symlink_to(target)
        return probe.is_symlink() and probe.read_bytes() == b"ok"
    except OSError:
        return False
    finally:
        for f in (probe, target):
            try:
                f.unlink()
            except OSError:
                pass


def main(argv: list[str]) -> int:
    drop_empty()                                  # also where links are off: that's where the empty files are
    if os.environ.get("IMAGINATION_LINK_MODELS", "1") == "0":
        return 0
    # on by default: a copy that's also in the shared folder becomes a link, but only where this volume really
    # holds links (IMAGINATION_DEDUPE=0 only lists them in duplicates.txt)
    apply = ("--dedupe" in argv or os.environ.get("IMAGINATION_DEDUPE", "1") != "0") and links_work(DATA)
    want = wanted()
    if not want:
        return 0
    roots = [Path(r) for r in SHARED.split(":") if r.strip()]
    skip = MODELS.resolve() if MODELS.exists() else MODELS
    found = find(set(want), roots, skip)
    linked = gb = 0
    for name, places in sorted(want.items()):
        for rel in sorted(places):
            dst = MODELS / rel
            if dst.is_symlink() and not dst.exists():
                dst.unlink()                      # a link to a file that's gone: let the studio download it
            if dst.exists() or name not in found:
                continue
            # the same folder name as the studio's (diffusion_models, vae, ...) wins over any other subfolder
            src = next((p for p in found[name] if p.parent.name == rel.parent.name), found[name][0])
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
            if not dst.is_symlink():              # an empty file, not a link: remove it so the studio downloads
                dst.unlink()
                continue
            linked += 1
            gb += src.stat().st_size / 1e9
            print(f"  {rel} -> {src}", flush=True)
    print(f"Shared models: linked {linked} file(s), {gb:.1f} GB Imagination Studio won't download again.", flush=True)
    share(found)

    dups = duplicates(found)
    dup_gb = sum(f.stat().st_size for f, _ in dups) / 1e9
    report = DATA / "duplicates.txt"
    if not dups:
        report.unlink(missing_ok=True)
        print("Duplicates: none.", flush=True)
        return 0
    if not apply:
        DATA.mkdir(parents=True, exist_ok=True)
        report.write_text(
            f"{len(dups)} file(s), {dup_gb:.1f} GB, are both in Imagination Studio's folder and in a shared models folder\n"
            "(same name and size). Nothing was deleted. To free the space, replace the studio's copies with links:\n"
            "  python3 /opt/choppers/link_models.py --dedupe\n\n"
            + "".join(f"{f.stat().st_size / 1e9:6.2f} GB  {f}\n          same as {twin}\n" for f, twin in dups),
            encoding="utf-8")
        print(f"Duplicates: {len(dups)} file(s), {dup_gb:.1f} GB, listed in {report} (nothing deleted).", flush=True)
        return 0
    freed = 0
    for f, twin in dups:
        tmp = f.with_name(f.name + ".link")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(twin)
        if not tmp.is_symlink():                 # an empty file, not a link: keep the real copy
            tmp.unlink()
            print(f"  can't link on this volume, kept: {f}", flush=True)
            continue
        size = f.stat().st_size
        os.replace(tmp, f)                       # the link takes the file's place in one step
        freed += size
        print(f"  replaced with a link: {f} -> {twin}", flush=True)
    report.unlink(missing_ok=True)
    print(f"Duplicates: replaced {len(dups)} file(s) with links, freed {freed / 1e9:.1f} GB.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
