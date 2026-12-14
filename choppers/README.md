# This copy (Choppers)

This repository is our own copy of
[Keys-Wasserman/Imagination-Studio-by-keys-Wasserman](https://github.com/Keys-Wasserman/Imagination-Studio-by-keys-Wasserman):
**Imagination Studio by keys+Wasserman, powered by TensorFold**, by **Keys (drowzeys)** and **Sam Wasserman /
Wasserman Productions**, under the Apache License 2.0 (see [LICENSE](../LICENSE) and [NOTICE](../NOTICE), kept
unchanged; every credit is in [CREDITS.md](../CREDITS.md)). It exists so the Choppers app can launch Imagination
Studio on RunPod from an image we build and control, even if upstream changes or disappears. The models it downloads
keep their own licences (several are non-commercial or have territory limits: [docs/licensing.md](../docs/licensing.md)).

- **Copied from:** upstream `main` at `16f00b462a5a389e2c5e19c2cbf7d9527ad526ea` (17 Nov 2026, version 4.5.0), full history.
- **Image:** every push to `main` builds `ghcr.io/drizzyaftermath/imagination-studio:latest` (and `:sha-<commit>`)
  with `.github/workflows/choppers-image.yml` from `choppers/Dockerfile`. Upstream ships no runtime image (its
  `Dockerfile.ghcr` is a carrier for a DGX Spark and a Mac), so ours is the machine its NVIDIA Linux install expects:
  Ubuntu 24.04 with the CUDA 13 toolkit, the studio's code unchanged in `/opt/imagination`, our parts in `/opt/choppers`.
- **Our changes:** none to the studio's code. Everything of ours is in `choppers/` and
  `.github/workflows/sync-upstream.yml` and `choppers-image.yml`, files upstream doesn't have, so merging their new
  commits doesn't conflict.
- **Make the package public once:** github.com › your profile › Packages › `imagination-studio` › Package settings ›
  Change visibility › Public, or RunPod can't download the image. It holds only Apache-2.0 code, no keys or models.

## What a Pod does (choppers/entry.sh)

1. **First start:** runs the studio's own installer, `oneshot-setup-rtx-6000.sh --yes --no-render`, into the volume.
   The core is pictures (Qwen-Image-2.1-Turbo) and FastH3 video with sound: about 100 GB of models and a few CUDA
   engines built for the Pod's GPU, 30 to 60 minutes. Meanwhile port 7870 shows a page with the current step.
   Later starts skip it (a minute or two), unless the version, the flags or the GPU's architecture changed (then it
   runs `--upgrade` and the installer again: it only fetches or builds what's missing).
2. **Then:** the studio itself (`scripts/app.sh`) on port 7870, listening for RunPod's proxy
   (`HOST=0.0.0.0`, `STUDIO_ALLOWED_HOSTS=<pod id>-7870.proxy.runpod.net`).

**GPU:** video needs a 96 GB card (RTX Pro 6000 Blackwell; docs/rtx-pro-6000.md). On a smaller card the Pod installs
pictures only (`--image-only`, 48 GB) and says so. Pod environment `IMAGINATION_SETUP_FLAGS` adds parts (e.g.
`--music --voice`, see [Install flags](../docs/installation.md#install-flags)); `HF_TOKEN` for the gated ones.

## Passcode and signing in

The studio guards everything reached from another device with its **access key** (`app/access.py`,
`<studio folder>/access-key`). The Choppers app sets `IMAGINATION_PASSCODE` when it deploys; `entry.sh` makes that the
access key and also writes it to `/workspace/imagination/passcode`. **Open** in the app goes to
`https://<pod id>-7870.proxy.runpod.net/?key=<passcode>`, which the studio turns into a cookie, so it signs in by
itself. Typing the passcode when the page asks works too.

## Auto-stop (Pod guard)

`choppers/pod_guard.py` is the same guard as the Choppers image (`docker/bin/pod_guard.py` in choppers-pod, via our
FreeField copy), started by `entry.sh` before the studio. It stops the Pod after 30 min with nothing running and after
8 h no matter what, and pings your phone 10 min before. It reads the Choppers settings on the volume
(`/workspace/choppers/config/server.json`), so the Auto-stop times, Stop/Terminate choice and ntfy address you set in
the Choppers app apply here too. Running here means: a job in the studio's queue, a job in its ComfyUI, the GPU
working, a big download, the first install, or typing in a terminal. Browsing the studio doesn't count.
Keep running for an hour: `python3 /opt/choppers/pod_guard.py extend 60` in the Pod's terminal. Turn it off with the
Pod environment variable `CHOPPERS_GUARD=0`. Log: `/workspace/imagination/guard.log`.

## Shared models and duplicates (link_models.py)

The studio looks for each model at one place under `/workspace/imagination/models`. At each start (before the
installer), `choppers/link_models.py` links every model file the installer would download that already exists in a
shared folder (`/workspace/models`, `/workspace/ComfyUI/models`, `/workspace/freefield/models`) into that place, so
the installer skips it. The list of files is read from the studio's own code (`app/discover.py`), so it follows
upstream. The other direction too: a model the studio downloaded itself into a ComfyUI folder (`diffusion_models`,
`text_encoders`, `vae`, `loras`, ...) is moved into `/workspace/models/<that folder>/` and a link is left behind, so
Choppers' ComfyUI and FreeField use it without downloading it again (an instant rename on the same volume; it never
overwrites a file already there; `IMAGINATION_SHARE_MODELS=0` turns it off). Files the studio downloaded itself that are in a shared folder too (same name and size) are replaced with links at
each start, once it has checked that the volume really holds links (otherwise they're only listed in
`/workspace/imagination/duplicates.txt`; `IMAGINATION_DEDUPE=0` on the Pod only lists them). `IMAGINATION_LINK_MODELS=0` turns it all off.

## Web terminal (port 7681)

The image has no RunPod `/start.sh`, so RunPod's own Web Terminal, SSH and Jupyter don't run on it. A browser terminal
(ttyd) runs instead on port 7681: `https://<pod id>-7681.proxy.runpod.net`, user `imagination`, password = the
passcode. The Choppers app shows it as **Terminal** on an Imagination Studio Pod. `CHOPPERS_TERMINAL=0` turns it off.
In it, `HOME` and `PREFIX` are the studio's, so the upstream docs' commands work as written, e.g.
`bash /opt/imagination/oneshot-setup-rtx-6000.sh --music` (then restart the Pod).

## Tailscale (brains and agents, tailscale.sh)

The studio's brains and agents answer only on the machine itself or through its Tailscale address, so through
RunPod's public link they are refused. The image runs Tailscale in userspace-networking mode (a Pod has no
`/dev/net/tun`) and, once the Pod is signed in, `tailscale serve` passes `https://imagination.<your tailnet>.ts.net`
(and `http://` on port 80) to the studio. The studio still asks for the passcode there.

- Sign in by itself: make a **reusable, ephemeral** auth key at https://login.tailscale.com/admin/settings/keys and set
  it as `TS_AUTHKEY` in the Pod's environment (a RunPod secret works: `{{ RUNPOD_SECRET_ts_authkey }}`).
- Or by hand: in the Pod's terminal run `tailscale up --hostname=imagination` and open the link it prints.
- HTTPS needs *HTTPS Certificates* on in the Tailscale admin console (DNS page); until then use the `http://` address.
- `TS_HOSTNAME` changes the name, `IMAGINATION_TAILSCALE=0` turns it off. Log: `/workspace/imagination/tailscale.log`.
- The node's state is kept in `/workspace/imagination/tailscale`; on a global volume it's on the Pod's own disk, so
  each new Pod signs in again (automatic with `TS_AUTHKEY`; an ephemeral key removes the old Pod from the tailnet).

## Agents' sign-ins (keep_signins.sh)

On a volume that refuses file permissions (a global volume) HOME is on the Pod's own disk, so the brains' and agents'
tools installed from the studio's Settings › Connections (Claude Code, Codex, Copilot CLI) and their sign-ins would be
gone on the next Pod. They're saved as one file, `/workspace/imagination/signins.tgz`, whenever they change (checked
every minute), and unpacked at the next start. It holds sign-in tokens: keep the volume to yourself. Log:
`/workspace/imagination/signins.log`.

## Fast starts on a global volume (build_cache.sh)

A global volume can't hold the studio's Python environment, so it's built on the Pod's own disk, 10 to 15 minutes on
every new Pod. After a successful install the build is saved as one file, `/workspace/imagination/buildcache/build-*.tar`
(a few GB up to about 20 GB; only the newest is kept), and a new Pod unpacks it instead of building. The first start
after an update, a new GPU architecture or new install flags still builds in full and then saves it.
`IMAGINATION_BUILD_CACHE=0` turns it off. The agents' sign-ins aren't in it (see above).

## Global volumes

RunPod's global volumes refuse some file operations a Python environment needs (setting permissions or file times,
on some also symbolic links: "Operation not permitted"). `entry.sh` tests the volume at each start; on such a volume
the environment, uv's Python and the CUDA engines go to the Pod's own disk (`/root/imagination`, built again on each
new Pod, about 10 to 15 minutes; give the Pod 80 GB of container disk), while the models, the studio folder
(projects, renders) and the logs stay on the volume. Shared models are linked only where the volume takes links.

## Volume layout (works next to Choppers and FreeField, also on a global volume)

Imagination Studio keeps everything in `/workspace/imagination` (`home/`, `opt/` = PREFIX, `models/`, `studio/` =
STUDIO_HOME, `passcode`, logs). Choppers uses `/workspace/choppers`, `/workspace/ComfyUI`, `/workspace/models` and
`/workspace/extra_model_paths.yaml`, FreeField `/workspace/freefield`, so none of them write to the same place, and all
can share one network or global volume mounted at `/workspace`. Make the volume big enough: about 130 GB for the core,
about 400 GB with `--all`.

## Updating from upstream (only when we choose to)

- **On GitHub:** Actions › **Sync from upstream** › Run workflow. It merges upstream's new commits into `main`,
  pushes, and rebuilds the image. Every Monday the same workflow only checks and lists what is new. (GitHub doesn't
  let a workflow push changes to other workflow files: if upstream changed `.github/workflows/`, use the script below.)
- **On your computer** (or when the button reports a conflict): `bash choppers/sync_upstream.sh`, or
  `bash choppers/sync_upstream.sh --check` to only look.
- **Roll back:** deploy an older `ghcr.io/drizzyaftermath/imagination-studio:sha-<commit>` tag (repo › Packages).
