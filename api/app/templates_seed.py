"""Built-in template catalogue.

Modelled on Vast.ai's recommended set. Port conventions follow theirs so the
concepts line up: 1111 is the instance portal, 8080 Jupyter, 6006 TensorBoard.
"""
from .models import Template

# PORTAL_CONFIG entries are pipe-separated `host:port:external:path:Name`, which
# is how the portal page knows what is running and what to link to.
PORTAL = "localhost:1111:11111:/:Instance Portal"

BUILTIN = [
    {
        "name": "NVIDIA CUDA",
        "description": "Clean CUDA base. Bring your own stack.",
        "image": "nvidia/cuda:12.4.1-runtime-ubuntu22.04",
        "launch_mode": "ssh",
        "ports": ["22/tcp"],
        "env": {},
        "recommended_disk_gb": 10.0,
        "recommended": True,
    },
    {
        "name": "PyTorch + Jupyter",
        "description": "PyTorch with a browser notebook and a terminal.",
        "image": "pytorch/pytorch:2.4.0-cuda12.4-cudnn9-runtime",
        "launch_mode": "jupyter",
        "ports": ["22/tcp", "8080/tcp", "6006/tcp", "1111/tcp"],
        "env": {
            "JUPYTER_DIR": "/workspace",
            "DATA_DIRECTORY": "/workspace/",
            "OPEN_BUTTON_PORT": "1111",
            "PORTAL_CONFIG": (
                f"{PORTAL}"
                "|localhost:8080:18080:/lab:Jupyter Lab"
                "|localhost:6006:16006:/:TensorBoard"
            ),
        },
        "onstart": (
            "pip install --no-cache-dir jupyterlab >/dev/null 2>&1; "
            "jupyter lab --ip=0.0.0.0 --port=8080 --allow-root "
            "--NotebookApp.token=\"$JUPYTER_TOKEN\" --no-browser"
        ),
        "recommended_disk_gb": 30.0,
        "recommended": True,
    },
    {
        "name": "Ubuntu + SSH",
        "description": "Plain Ubuntu with a shell. Smallest possible start.",
        "image": "ubuntu:24.04",
        "launch_mode": "ssh",
        "ports": ["22/tcp"],
        "env": {},
        "recommended_disk_gb": 5.0,
        "recommended": True,
    },
    {
        "name": "vLLM (OpenAI API)",
        "description": "Serve an LLM behind an OpenAI-compatible endpoint.",
        "image": "vllm/vllm-openai:latest",
        "launch_mode": "entrypoint",
        "ports": ["8000/tcp"],
        "env": {
            "MODEL": "Qwen/Qwen2.5-0.5B-Instruct",
            "PORTAL_CONFIG": "localhost:8000:18000:/v1/models:vLLM (OpenAI API)",
        },
        "onstart": None,
        # Serving needs real VRAM; do not offer this on a 6 GB card.
        "extra_filters": {"gpu_ram": {"gte": 16}},
        "recommended_disk_gb": 40.0,
        "recommended": True,
    },
    {
        "name": "Ollama",
        "description": "Run open models locally with a simple HTTP API.",
        "image": "ollama/ollama:latest",
        "launch_mode": "entrypoint",
        "ports": ["11434/tcp"],
        "env": {"PORTAL_CONFIG": "localhost:11434:11434:/:Ollama API"},
        "extra_filters": {"gpu_ram": {"gte": 8}},
        "recommended_disk_gb": 40.0,
        "recommended": True,
    },
    {
        "name": "Jupyter (slim)",
        "description": "JupyterLab on a small base. Fast to pull, no CUDA stack.",
        "image": "python:3.11-slim",
        "launch_mode": "jupyter",
        "ports": ["22/tcp", "8080/tcp", "1111/tcp"],
        "env": {
            "JUPYTER_DIR": "/workspace",
            "PORTAL_CONFIG": f"{PORTAL}|localhost:8080:18080:/lab:Jupyter Lab",
        },
        "onstart": None,
        "recommended_disk_gb": 5.0,
        "recommended": True,
    },
    {
        "name": "FieldForge solver",
        "description": "FieldForge MoM + OrthoRoute router over ssh. Bootstrap ships the sources.",
        # Multi-arch runtime base so the same template schedules on an amd64
        # 3090 host and the aarch64 Spark; the solver sources are rsynced in by
        # kicad-web's bootstrap path rather than baked.
        "image": "nvidia/cuda:13.0.1-runtime-ubuntu24.04",
        "launch_mode": "ssh",
        "ports": ["22/tcp", "9425/tcp"],
        "env": {
            "FF_MOM_GPU": "1",
            "PORTAL_CONFIG": "localhost:9425:19425:/:gpu-router (WebSocket)",
        },
        # The bootstrap rsyncs sources in and builds a venv, so the image needs
        # rsync and python before it arrives. onstart defines the container's
        # lifetime, hence the idle loop after the install.
        "onstart": (
            "export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null 2>&1; "
            "apt-get install -y -qq rsync python3 python3-venv python3-pip "
            ">/dev/null 2>&1; touch /vastre-ready; while true; do sleep 3600; done"
        ),
        # cupy-cuda13x needs a 13.x driver; a CUDA 12.8 host would import-fail
        # after the rental has already been paid for.
        "extra_filters": {"cuda_max_good": {"gte": 13.0}},
        "recommended_disk_gb": 20.0,
        "recommended": True,
    },
    {
        "name": "Python HTTP demo",
        "description": "Tiny web server. Useful for proving port mapping works.",
        "image": "python:3.11-alpine",
        "launch_mode": "entrypoint",
        "ports": ["8080/tcp"],
        "env": {"PORTAL_CONFIG": "localhost:8080:18080:/:Demo web server"},
        "onstart": "echo hello-from-vastre > /index.html && cd / && python -m http.server 8080",
        "recommended_disk_gb": 2.0,
        "recommended": False,
    },
]


def seed(db):
    """Insert any built-in template that is not already present, by name."""
    existing = {t.name for t in db.query(Template).all()}
    added = 0
    for spec in BUILTIN:
        if spec["name"] in existing:
            continue
        db.add(
            Template(
                name=spec["name"],
                description=spec.get("description"),
                image=spec["image"],
                launch_mode=spec["launch_mode"],
                ports=spec.get("ports") or [],
                env=spec.get("env") or {},
                onstart=spec.get("onstart"),
                extra_filters=spec.get("extra_filters") or {},
                recommended_disk_gb=spec.get("recommended_disk_gb", 10.0),
                recommended=spec.get("recommended", False),
            )
        )
        added += 1
    if added:
        db.commit()
    return added
