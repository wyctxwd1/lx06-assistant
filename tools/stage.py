"""Offline source overlay for an owner's trusted, unpacked LX06 ARM64 runtime."""
from pathlib import Path
from hashlib import sha256
import argparse
import ipaddress
import os
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent.parent


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def stage(runtime, output, speaker):
    # Only the release runtime and libraries are reused. Never copy a router
    # root, configuration directory, credentials, user profile, or log files.
    if output.is_relative_to(ROOT) or output.is_relative_to(runtime):
        raise SystemExit("Use a fresh directory outside the checkout and runtime")
    address = ipaddress.IPv4Address(speaker)
    if not any(address in ipaddress.ip_network(n) for n in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise SystemExit("Expected an RFC 1918 speaker address")
    os.umask(0o077)
    output.mkdir(mode=0o700)
    base = output / "lx06"
    app = base / "assistant"
    app.mkdir(parents=True)

    def copy(root, relative):
        src = root / relative
        dst = base / relative
        if not src.is_file() or src.resolve() != src or not src.is_relative_to(root):
            raise ValueError(relative)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        dst.chmod(0o700 if os.access(src, os.X_OK) else 0o600)

    for line in (ROOT / "tools/runtime.sha256").read_text().splitlines():
        checksum, relative = line.split("  ", 1)
        if ".." in Path(relative).parts or Path(relative).is_absolute():
            raise ValueError(relative)
        copy(runtime, relative)
        if digest(base / relative) != checksum:
            raise ValueError("Runtime component mismatch: " + relative)

    for pattern in ("assistant/*.py", "assistant/voice_prompt.txt", "assistant/core/prompt.txt",
                    "assistant/runtime/bin/python", "assistant/runtime/bin/ssh",
                    "LX06-音频共享/audio.py", "LX06-音频共享/device.sh", "check", "report", "voice"):
        for src in ROOT.glob(pattern):
            if src.name.startswith(("test_", "bench_")) or src.name == "echo.py":
                continue
            copy(ROOT, src.relative_to(ROOT))
    audio = base / "LX06-音频共享/audio.py"
    template = audio.read_text()
    if template.count('"192.0.2.1"') != 1:
        raise ValueError("Invalid address template")
    audio.write_text(template.replace('"192.0.2.1"', '"' + str(address) + '"'))

    for target, pkg in [("lx06-core-linux-arm64", "."), ("lx06-route", "./voicewatch")]:
        subprocess.run(["go", "build", "-buildvcs=false", "-trimpath", "-ldflags=-s -w",
                        "-o", str(app / target), pkg], check=True, cwd=ROOT / "sources/assistant",
                       env=dict(os.environ, GOOS="linux", GOARCH="arm64", CGO_ENABLED="0"))
    sums = base / "SHA256SUMS"
    sums.write_text("".join(f"{digest(p)}  {p.relative_to(base)}\n"
                            for p in sorted(base.rglob("*")) if p.is_file()))
    # Preserve the operator's current UCI settings on upgrade.
    shutil.copytree(ROOT / "openwrt", output / "openwrt")
    runner = output / "openwrt/usr/libexec/lx06-run"
    text = runner.read_text()
    if text.count("@LX06_MANIFEST_SHA256@") != 1:
        raise ValueError("Invalid service template")
    runner.write_text(text.replace("@LX06_MANIFEST_SHA256@", digest(sums)))
    print("Private staging directory created. No live files were changed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--speaker-ip", required=True)
    args = parser.parse_args()
    stage(args.runtime.resolve(), args.output.resolve(), args.speaker_ip)
