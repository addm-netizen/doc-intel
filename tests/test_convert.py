"""lo_convert and to_png failure paths, with a fake soffice."""

import stat
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from doc_intel import formats
from doc_intel.dossier import JobFailure
from doc_intel.formats import lo_convert, to_png

PPTX = b"PK\x03\x04garbage"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """Install a fake soffice script; records the work dir it was given."""
    seen = tmp_path / "seen"

    def install(body: str) -> None:
        script = tmp_path / "fake-soffice"
        script.write_text(
            "#!/bin/sh\n"
            'for a; do case "$a" in -env:UserInstallation=file://*) '
            'p="${a#-env:UserInstallation=file://}"; '
            f'echo "${{p%/profile}}" > {seen};; esac; done\n' + body
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(formats, "_SOFFICE", str(script))

    install.seen = seen
    return install


def assert_failed_and_cleaned(fake, **kw):
    with pytest.raises(JobFailure) as err:
        lo_convert(PPTX, "pptx", "pdf", **kw)
    assert err.value.code == "convert_failed"
    assert not Path(fake.seen.read_text().strip()).exists()
    return err.value


def test_nonzero_exit(fake):
    fake("exit 3\n")
    assert_failed_and_cleaned(fake)


def test_missing_output(fake):
    fake("exit 0\n")
    assert_failed_and_cleaned(fake)


def test_soffice_not_found(monkeypatch):
    monkeypatch.setattr(formats, "_SOFFICE", "/nonexistent/soffice")
    with pytest.raises(JobFailure) as err:
        lo_convert(PPTX, "pptx", "pdf")
    assert err.value.code == "convert_failed"


def test_success_returns_output(fake):
    fake(
        'for a; do last="$a"; done\nd=""; while [ $# -gt 1 ]; do '
        '[ "$1" = --outdir ] && d="$2"; shift; done\nmkdir -p "$d"; echo ok > "$d/in.pdf"\n'
    )
    assert lo_convert(PPTX, "pptx", "pdf") == b"ok\n"


OUTPUT = (
    'd=""; while [ $# -gt 1 ]; do [ "$1" = --outdir ] && d="$2"; shift; done\n'
    'mkdir -p "$d"; echo ok > "$d/in.pdf"\n'
)


def test_crash_is_retried_once(fake, tmp_path):
    count = tmp_path / "count"
    fake(f'echo x >> {count}\n[ "$(wc -l < {count})" -ge 2 ] || exit 134\n' + OUTPUT)
    assert lo_convert(PPTX, "pptx", "pdf") == b"ok\n"
    assert count.read_text().count("x") == 2


def test_two_crashes_fail(fake, tmp_path):
    count = tmp_path / "count"
    fake(f"echo x >> {count}\nexit 134\n")
    assert_failed_and_cleaned(fake)
    assert count.read_text().count("x") == 2


def test_one_soffice_at_a_time(fake, tmp_path):
    log = tmp_path / "log"
    fake(f"echo start >> {log}\nsleep 0.3\necho end >> {log}\n" + OUTPUT)
    with ThreadPoolExecutor(3) as ex:
        assert list(ex.map(lambda _: lo_convert(PPTX, "pptx", "pdf"), range(3))) == [b"ok\n"] * 3
    assert log.read_text().split() == ["start", "end"] * 3


def test_timeout_kills_whole_process_group(fake, tmp_path):
    pidfile = tmp_path / "child.pid"
    fake(f"sleep 60 &\necho $! > {pidfile}\nwait\n")
    t0 = time.monotonic()
    err = assert_failed_and_cleaned(fake, timeout_s=1)
    assert "timed out" in err.message
    assert time.monotonic() - t0 < 10
    pid = int(pidfile.read_text())
    time.sleep(0.2)
    try:  # a killed orphan may linger as an unreaped zombie
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        state = "gone"
    assert state in ("Z", "gone")


def test_valid_magic_but_garbage_body_is_convert_failed():
    if not Path("/usr/bin/soffice").exists():
        pytest.skip("needs LibreOffice")
    with pytest.raises(JobFailure) as err:
        lo_convert(PPTX, "pptx", "pdf")
    assert err.value.code == "convert_failed"


def test_to_png_corrupt_image():
    with pytest.raises(JobFailure) as err:
        to_png(b"RIFF\x00\x00\x00\x00WEBPVP8 garbage")
    assert err.value.code == "convert_failed"


def test_to_png_rejects_huge_images(monkeypatch):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (100, 100)).save(buf, "PNG")
    monkeypatch.setattr(formats, "MAX_IMAGE_PIXELS", 9_999)
    with pytest.raises(JobFailure) as err:
        to_png(buf.getvalue())
    assert err.value.code == "convert_failed"
    monkeypatch.setattr(formats, "MAX_IMAGE_PIXELS", 10_000)
    assert to_png(buf.getvalue()).startswith(bytes.fromhex("89") + b"PNG")
