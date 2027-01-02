"""One-click local-model setup for EVE (owner-approved, zero budget).

Goal: Housein presses ONE button in EVE, reads the frank cost, says
yes, and EVE does the rest — download the official Ollama installer
for Windows, install it, pull one small model (~3B class, ~2 GB),
verify it answers. No terminal, no Python, no paid anything.

Hard rules, enforced in code (not just promised):

- **Never auto-download.** ``plan()`` / ``detect()`` / ``status()``
  touch no network downloads and run no subprocess. The only entry
  that downloads or installs is ``run(approved=True)``; without the
  explicit approval flag it returns ``awaiting_approval`` and calls
  nothing. One approval covers exactly what the plan printed:
  installer + one named model, nothing else.
- **Official source only.** The installer URL must be https on
  ``ollama.com``; any other host is refused before a byte moves.
  The downloaded file must look like a Windows executable (``MZ``
  header) and is written atomically (``.part`` then rename).
- **Small model only.** The model must pass the same 8 GB gate as
  ``eve.model_router.model_fits`` (~3B class). Default
  ``qwen2.5:3b`` (~1.9 GB) for its Arabic; ``llama3.2:3b``
  (~2.0 GB) is the alternative.
- **Frank sizes.** Installer ≈ 1 GB (Ollama's size changes between
  releases — stated as approximate), model ≈ 2 GB, total download
  ≈ 3 GB, keep ≈ 5 GB free disk. On a slow connection this takes a
  while; progress is reported per stage so it never looks frozen.
- **Windows paths.** Ollama installs to
  ``%LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe`` and models live in
  ``%USERPROFILE%\\.ollama\\models``; the installer is downloaded to
  ``%LOCALAPPDATA%\\EVE\\downloads\\OllamaSetup.exe``.

Installed-but-down is not an error: if ``ollama app.exe`` exists
but the local server does not answer, the approved run starts the
app and polls until the server is up (or says frankly that it did
not come up) instead of asking the owner to open it by hand or
re-downloading the installer. Before any download a disk preflight
checks free space and refuses early, with the numbers, rather than
failing halfway through gigabytes.

Stages (``state`` in every status snapshot):
``idle -> awaiting_approval -> downloading_installer -> installing
-> pulling_model -> verifying -> done`` (or ``error`` / ``cancelled``
from any stage). Already-installed pieces are skipped: if Ollama and
the model are already there, ``run`` verifies and finishes without
downloading anything.

Everything external (HTTP opener, subprocess runner, filesystem
probes, platform) is injectable so tests run fully mocked and are
labelled as such; nothing here downloads during tests.
Standard library only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path, PureWindowsPath

from eve.model_router import model_fits

OFFICIAL_INSTALLER_URL = "https://ollama.com/download/OllamaSetup.exe"
OFFICIAL_HOST = "ollama.com"
OLLAMA_HOST = "http://127.0.0.1:11434"

# Frank, approximate sizes — labelled approximate wherever shown.
INSTALLER_SIZE_GB_APPROX = 1.0     # Ollama's installer; varies by release
MODELS = {
    # name -> (approx download GB, Arabic note)
    "qwen2.5:3b": (1.9, "الأقوى في العربي في الفئة دي — الاختيار الافتراضي"),
    "llama3.2:3b": (2.0, "بديل كويس، عربي أضعف شوية من qwen"),
    "qwen2.5:1.5b": (1.0, "أخف وأسرع، بس أضعف في الفهم"),
    "llama3.2:1b": (1.3, "أخف، للتجربة السريعة بس"),
}
DEFAULT_MODEL = "qwen2.5:3b"
FREE_DISK_GB_RECOMMENDED = 5

STATES = ("idle", "awaiting_approval", "downloading_installer",
          "installing", "pulling_model", "verifying", "done",
          "error", "cancelled")


class SetupError(RuntimeError):
    """A setup stage failed; message is owner-readable Arabic."""


def windows_paths(env: dict | None = None) -> dict:
    """The Windows locations this setup reads/writes (pure, testable).

    Uses PureWindowsPath so the paths are correct Windows paths even
    when computed/tested on Linux.
    """
    env = dict(os.environ if env is None else env)
    local = PureWindowsPath(env.get("LOCALAPPDATA")
                            or r"C:\Users\Default\AppData\Local")
    profile = PureWindowsPath(env.get("USERPROFILE") or r"C:\Users\Default")
    return {
        "ollama_exe": str(local / "Programs" / "Ollama" / "ollama.exe"),
        "ollama_app": str(local / "Programs" / "Ollama" / "ollama app.exe"),
        "models_dir": str(profile / ".ollama" / "models"),
        "download_dir": str(local / "EVE" / "downloads"),
        "installer_path": str(local / "EVE" / "downloads" / "OllamaSetup.exe"),
    }


def validate_installer_url(url: str) -> str:
    """Only the official Ollama site over https. Anything else: refuse."""
    parsed = urllib.parse.urlparse(str(url))
    if parsed.scheme != "https" or parsed.hostname != OFFICIAL_HOST:
        raise SetupError(
            f"رابط التثبيت ده مش من الموقع الرسمي ({OFFICIAL_HOST})، "
            "فمش هنزل منه حاجة.")
    return str(url)


def validate_model(model: str) -> str:
    """Only known small models that fit the 8 GB gate."""
    model = str(model or "").strip()
    if model not in MODELS:
        raise SetupError(
            f"النموذج {model or '(فاضي)'} مش من النماذج الصغيرة المعتمدة "
            f"({', '.join(MODELS)}).")
    fits, why = model_fits(model)
    if not fits:
        raise SetupError(why)
    return model


def setup_plan(model: str = DEFAULT_MODEL, env: dict | None = None) -> dict:
    """What one click WOULD do, with frank sizes. Downloads nothing."""
    model = validate_model(model)
    model_gb, note = MODELS[model]
    paths = windows_paths(env)
    total_gb = round(INSTALLER_SIZE_GB_APPROX + model_gb, 1)
    return {
        "model": model,
        "model_note": note,
        "installer_url": OFFICIAL_INSTALLER_URL,
        "installer_size_gb_approx": INSTALLER_SIZE_GB_APPROX,
        "model_size_gb_approx": model_gb,
        "total_download_gb_approx": total_gb,
        "free_disk_gb_recommended": FREE_DISK_GB_RECOMMENDED,
        "paths": paths,
        "approval_required": True,
        "steps": [
            f"تنزيل مثبت Ollama الرسمي من {OFFICIAL_HOST} "
            f"(حوالي {INSTALLER_SIZE_GB_APPROX:g} جيجا)",
            "تثبيت Ollama على الويندوز (من غير ما تفتح أي حاجة بنفسك)",
            f"تنزيل نموذج {model} (حوالي {model_gb:g} جيجا) — {note}",
            "تجربة النموذج والتأكد إنه بيرد، وبعدها EVE تستخدمه تلقائيًا",
        ],
        "frank_text": (
            f"بصراحة قبل ما نبدأ: هننزل حوالي {total_gb:g} جيجا إجمالًا "
            f"(مثبت Ollama حوالي {INSTALLER_SIZE_GB_APPROX:g} جيجا + نموذج "
            f"{model} حوالي {model_gb:g} جيجا)، فخلي عندك حوالي "
            f"{FREE_DISK_GB_RECOMMENDED} جيجا فاضية على الهارد. على نت بطيء "
            "ده هياخد وقت، وهوريك التقدم خطوة بخطوة. كله مجاني ومحلي على "
            "جهازك، ومفيش حاجة هتتنزل إلا لما توافق."),
    }


class ModelSetup:
    """State machine for the one-click setup. Thread-safe snapshots.

    Injectables (tests use labelled mocks for all of them):
    ``opener`` (urllib-style), ``runner`` (subprocess.run-style),
    ``popen`` (subprocess.Popen-style, starts the Ollama app),
    ``disk_usage`` (shutil.disk_usage-style), ``sleep_fn``,
    ``exists`` (path -> bool), ``which`` (shutil.which-style),
    ``platform`` (sys.platform-style), ``env``.
    """

    def __init__(self, model: str = DEFAULT_MODEL, opener=None,
                 runner=None, exists=None, which=None, platform=None,
                 env: dict | None = None, host: str = OLLAMA_HOST,
                 progress_cb=None, popen=None, disk_usage=None,
                 sleep_fn=time.sleep, start_timeout_s: float = 30.0,
                 poll_interval_s: float = 1.0) -> None:
        self.model = validate_model(model)
        self._opener = opener or urllib.request.urlopen
        self._runner = runner or subprocess.run
        self._popen = popen or subprocess.Popen
        self._disk_usage = disk_usage or shutil.disk_usage
        self._sleep = sleep_fn
        self._start_timeout_s = max(0.0, float(start_timeout_s))
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._exists = exists or (lambda p: Path(p).exists())
        self._which = which or shutil.which
        self._platform = platform if platform is not None else sys.platform
        self._env = env
        self.host = host.rstrip("/")
        self._progress_cb = progress_cb
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = "idle"
        self._stage_text = "لسه ما بدأناش."
        self._percent: float | None = None
        self._error: str | None = None
        self._log: list[dict] = []

    # -- status ---------------------------------------------------------
    def _set(self, state: str, text: str,
             percent: float | None = None) -> None:
        with self._lock:
            self._state = state
            self._stage_text = text
            if percent is not None:
                self._percent = round(max(0.0, min(100.0, percent)), 1)
            self._log.append({"ts": time.time(), "state": state,
                              "text": text, "percent": self._percent})
            self._log = self._log[-100:]
            snapshot = self._snapshot_locked()
        if self._progress_cb is not None:
            try:
                self._progress_cb(snapshot)
            except Exception:
                pass  # a broken UI callback must not break setup

    def _snapshot_locked(self) -> dict:
        return {"state": self._state, "stage_text": self._stage_text,
                "percent": self._percent, "model": self.model,
                "error": self._error,
                "running": self._state in (
                    "downloading_installer", "installing",
                    "pulling_model", "verifying")}

    def status(self) -> dict:
        with self._lock:
            snapshot = self._snapshot_locked()
            snapshot["log"] = list(self._log[-10:])
        return snapshot

    def plan(self) -> dict:
        return setup_plan(self.model, env=self._env)

    # -- detection (no downloads, no subprocess) -------------------------
    def _tags(self, timeout: float = 1.5) -> list[str] | None:
        """Installed model names from the local server, None if down."""
        try:
            request = urllib.request.Request(f"{self.host}/api/tags")
            with self._opener(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
            return [str(m["name"]) for m in (data.get("models") or [])
                    if isinstance(m, dict) and m.get("name")]
        except Exception:
            return None

    def detect(self) -> dict:
        """{ollama_installed, server_running, model_present, ready}."""
        paths = windows_paths(self._env)
        installed = bool(self._exists(paths["ollama_exe"])
                         or self._exists(paths["ollama_app"])
                         or self._which("ollama"))
        names = self._tags()
        server = names is not None
        model_present = bool(names) and self.model in names
        return {"ollama_installed": installed, "server_running": server,
                "model_present": model_present,
                "ready": bool(server and model_present),
                "installed_models": names or [],
                "paths": paths}

    # -- disk preflight (before any download) ----------------------------
    def required_free_gb(self, found: dict) -> float:
        """Free disk the remaining work needs, 0 when nothing downloads.

        Installer + model keeps the plan's frank 5 GB; a model-only
        pull needs the model plus working margin."""
        if not found["ollama_installed"] and not found["server_running"]:
            return float(FREE_DISK_GB_RECOMMENDED)
        if not found["model_present"]:
            return round(MODELS[self.model][0] + 1.0, 1)
        return 0.0

    def _free_disk_gb(self) -> float | None:
        """Free GB on the drive EVE/Ollama will write to, or None
        when it cannot be measured (then we do not block on a guess)."""
        paths = windows_paths(self._env)
        candidates = [paths["download_dir"], paths["models_dir"],
                      str(Path.home()), os.getcwd()]
        for candidate in candidates:
            probe = Path(candidate)
            # Nearest existing ancestor: the download/models folders
            # may not exist yet, but their drive does.
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            try:
                return self._disk_usage(str(probe)).free / 1e9
            except Exception:
                continue
        return None

    def check_disk_space(self, found: dict) -> dict:
        """Preflight: refuse early, with numbers, if disk is short."""
        required = self.required_free_gb(found)
        free = self._free_disk_gb() if required else None
        result = {"required_free_gb": required,
                  "free_gb": (round(free, 1) if free is not None
                              else None),
                  "ok": free is None or free >= required}
        if not result["ok"]:
            raise SetupError(
                f"المساحة الفاضية على الهارد حوالي {free:.1f} جيجا بس، "
                f"والمحتاج حوالي {required:g} جيجا عشان التنزيل يكمل "
                "من غير ما يقطع في النص. فضّي مساحة ودوس الزرار تاني، "
                "وما نزلتش حاجة.")
        return result

    # -- installed-but-down: start the app, then poll -------------------
    def start_ollama_app(self) -> bool:
        """Start ``ollama app.exe`` and poll until the server answers.

        True when the server is up (already, or after starting);
        False when the app is not there, fails to start, or does not
        come up within the timeout. Only called from the approved
        run / pull path, never from detect()/plan()/status()."""
        if self._tags(timeout=1.5) is not None:
            return True
        app = windows_paths(self._env)["ollama_app"]
        if not self._exists(app):
            return False
        self._set("installing",
                  "Ollama متثبت بس مش شغال، بشغله أنا وبستناه يقوم…")
        try:
            self._popen([app], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
        except Exception:
            return False
        deadline = time.monotonic() + self._start_timeout_s
        while True:
            self._check_cancel()
            if self._tags(timeout=1.5) is not None:
                return True
            if time.monotonic() >= deadline:
                return False
            self._sleep(self._poll_interval_s)

    # -- stages (only reachable via run(approved=True)) ------------------
    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise SetupError("اتلغت بطلبك. مفيش حاجة اتكملت بعد النقطة دي.")

    def download_installer(self, url: str = OFFICIAL_INSTALLER_URL,
                           dest: str | None = None) -> str:
        """Stream the official installer to disk with progress.

        Refuses non-official URLs and non-executable payloads.
        Caller (``run``) is responsible for the approval gate.
        """
        validate_installer_url(url)
        dest = dest or windows_paths(self._env)["installer_path"]
        dest_path = Path(dest)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_suffix(dest_path.suffix + ".part")
        self._set("downloading_installer",
                  "بنزل مثبت Ollama الرسمي…", 0)
        request = urllib.request.Request(
            url, headers={"User-Agent": "EVE-ModelSetup"})
        downloaded = 0
        try:
            with self._opener(request, timeout=60) as response:
                total = 0
                headers = getattr(response, "headers", None)
                if headers is not None:
                    try:
                        total = int(headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        total = 0
                with open(part_path, "wb") as handle:
                    while True:
                        self._check_cancel()
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        downloaded += len(chunk)
                        percent = (100 * downloaded / total) if total else None
                        self._set(
                            "downloading_installer",
                            f"بنزل مثبت Ollama: {downloaded / 1e6:.0f} ميجا"
                            + (f" من {total / 1e6:.0f}" if total else "")
                            + "…",
                            percent)
        except SetupError:
            part_path.unlink(missing_ok=True)
            raise
        except Exception as error:
            part_path.unlink(missing_ok=True)
            raise SetupError(
                f"تنزيل المثبت فشل ({type(error).__name__}: {error}). "
                "اتأكد من النت وجرب تاني.") from error
        if downloaded == 0:
            part_path.unlink(missing_ok=True)
            raise SetupError("الملف اللي نزل فاضي، فمش هستخدمه.")
        with open(part_path, "rb") as handle:
            magic = handle.read(2)
        if magic != b"MZ":
            part_path.unlink(missing_ok=True)
            raise SetupError(
                "الملف اللي نزل مش برنامج ويندوز سليم، فمسحته ومش هشغله.")
        part_path.replace(dest_path)
        self._set("downloading_installer", "المثبت نزل سليم.", 100)
        return str(dest_path)

    def install(self, installer_path: str) -> None:
        """Run the Ollama installer silently (Inno Setup flags)."""
        if not str(self._platform).startswith("win"):
            raise SetupError(
                "التثبيت التلقائي ده للويندوز بس. على النظام ده ثبت "
                "Ollama بنفسك من ollama.com وبعدين ارجع لي.")
        self._set("installing", "بثبت Ollama على الويندوز…")
        self._check_cancel()
        try:
            result = self._runner(
                [installer_path, "/VERYSILENT", "/SUPPRESSMSGBOXES",
                 "/NORESTART"],
                timeout=900, capture_output=True, text=True)
        except Exception as error:
            raise SetupError(
                f"تشغيل المثبت فشل ({type(error).__name__}: {error})."
            ) from error
        if getattr(result, "returncode", 1) != 0:
            raise SetupError(
                f"المثبت خلص بكود خطأ {result.returncode}. جرب تشغله "
                "بنفسك من مجلد التنزيلات، أو جرب تاني.")
        self._set("installing", "Ollama اتثبت.", 100)

    def pull_model(self) -> None:
        """Pull the small model via the local Ollama API, with progress.

        Waits briefly for the freshly installed server to come up.
        """
        self._set("pulling_model",
                  f"بنزل نموذج {self.model} (حوالي "
                  f"{MODELS[self.model][0]:g} جيجا)…", 0)
        if self._tags(timeout=2.0) is None:
            # Fresh install whose app did not auto-start, or the
            # owner closed it: start it ourselves and poll.
            self.start_ollama_app()
        deadline = time.time() + 60
        while self._tags(timeout=2.0) is None:
            self._check_cancel()
            if time.time() > deadline:
                raise SetupError(
                    "Ollama اتثبت بس السيرفر المحلي ما قامش. اقفل EVE "
                    "وافتحها تاني، أو افتح Ollama من قائمة ابدأ مرة.")
            self._sleep(2)
        body = json.dumps({"model": self.model,
                           "stream": True}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.host}/api/pull", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with self._opener(request, timeout=3600) as response:
                while True:
                    self._check_cancel()
                    line = response.readline()
                    if not line:
                        break
                    try:
                        event = json.loads(line.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if event.get("error"):
                        raise SetupError(
                            f"تنزيل النموذج فشل: {event['error']}")
                    total = int(event.get("total") or 0)
                    completed = int(event.get("completed") or 0)
                    percent = (100 * completed / total) if total else None
                    status_text = str(event.get("status") or "بنزل…")
                    self._set("pulling_model",
                              f"تنزيل النموذج: {status_text}"
                              + (f" ({completed / 1e9:.2f} من "
                                 f"{total / 1e9:.2f} جيجا)" if total else ""),
                              percent)
        except SetupError:
            raise
        except Exception as error:
            raise SetupError(
                f"تنزيل النموذج فشل ({type(error).__name__}: {error}). "
                "اتأكد من النت ومساحة الهارد وجرب تاني.") from error
        self._set("pulling_model", "النموذج نزل.", 100)

    def verify(self) -> dict:
        """Prove the model is present and answers a tiny prompt."""
        self._set("verifying", "بتأكد إن النموذج شغال وبيرد…")
        names = self._tags(timeout=3.0)
        if not names or self.model not in names:
            raise SetupError(
                f"النموذج {self.model} مش ظاهر في Ollama بعد التنزيل. "
                "جرب تاني أو اختار نموذج تاني.")
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "user", "content": "قول: تمام"}],
            "stream": False,
            "options": {"num_ctx": 512, "num_predict": 16},
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{self.host}/api/chat", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with self._opener(request, timeout=180) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as error:
            raise SetupError(
                f"النموذج موجود بس ما ردش ({type(error).__name__}: "
                f"{error}). أول تشغيل على 8 جيجا ممكن يبقى بطيء، "
                "جرب تاني.") from error
        text = str((data.get("message") or {}).get("content") or "").strip()
        if not text:
            raise SetupError("النموذج رد برد فاضي، فمش هعتبره جاهز.")
        return {"model": self.model, "reply_excerpt": text[:80]}

    # -- the one click ----------------------------------------------------
    def run(self, approved: bool = False) -> dict:
        """Run the whole flow. WITHOUT ``approved=True``: do nothing.

        Returns the final status snapshot (plus plan/detect context).
        Already-installed pieces are skipped, so re-running after a
        failure resumes instead of re-downloading gigabytes.
        """
        if approved is not True:
            if not self.status()["running"]:
                self._set("awaiting_approval",
                          "مستنية موافقتك قبل ما أنزل أي حاجة.")
            return {**self.status(), "plan": self.plan(),
                    "approved": False}
        self._cancel.clear()
        with self._lock:
            self._error = None
        try:
            found = self.detect()
            if found["ready"]:
                self._set("done",
                          f"النموذج {self.model} موجود وشغال أصلًا، "
                          "ما نزلتش حاجة.", 100)
                return {**self.status(), "approved": True,
                        "detect": found}
            if found["ollama_installed"] and not found["server_running"]:
                # Installed but server down: start ollama app.exe
                # ourselves and poll; never re-download ~1 GB for
                # nothing, and only ask the owner if that fails.
                if not self.start_ollama_app():
                    raise SetupError(
                        "Ollama متثبت بس ما قامش لما شغلته. افتحه مرة "
                        "من قائمة ابدأ وبعدين دوس الزرار تاني، ومش "
                        "هنزل المثبت من جديد.")
                found = self.detect()
                if found["ready"]:
                    proof = self.verify()
                    self._set("done",
                              f"تمام يا حسين، شغلت Ollama ونموذج "
                              f"{self.model} موجود وبيرد. EVE هتستخدمه "
                              "تلقائيًا من دلوقتي.", 100)
                    return {**self.status(), "approved": True,
                            "verify": proof, "detect": found}
            # Disk preflight before a single byte downloads.
            disk = self.check_disk_space(found)
            if not found["ollama_installed"] and not found["server_running"]:
                installer = self.download_installer()
                self.install(installer)
            if not found["model_present"]:
                self.pull_model()
            proof = self.verify()
            self._set("done",
                      f"تمام يا حسين، نموذج {self.model} بقى جاهز وبيرد. "
                      "EVE هتستخدمه تلقائيًا من دلوقتي.", 100)
            return {**self.status(), "approved": True, "verify": proof,
                    "disk": disk}
        except SetupError as error:
            cancelled = self._cancel.is_set()
            with self._lock:
                self._error = str(error)
            self._set("cancelled" if cancelled else "error", str(error))
            return {**self.status(), "approved": True}
        except Exception as error:  # never crash the UI thread silently
            with self._lock:
                self._error = f"{type(error).__name__}: {error}"
            self._set("error",
                      f"حصل خطأ غير متوقع ({type(error).__name__}: "
                      f"{error}). ما اتنزلش حاجة زيادة.")
            return {**self.status(), "approved": True}

    def start_in_thread(self, approved: bool = False) -> dict:
        """Web-UI entry: approval gate first, then run in background."""
        if approved is not True:
            return self.run(approved=False)
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return {**self.status(), "approved": True,
                        "note": "الإعداد شغال أصلًا."}
            self._thread = threading.Thread(
                target=self.run, kwargs={"approved": True}, daemon=True)
            self._thread.start()
        return {**self.status(), "approved": True}

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()
