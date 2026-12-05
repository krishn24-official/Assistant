"""Static checks for the Android tidy-up and the set_reminder removal (the Android
build, lint and JUnit tests run separately with Gradle)."""
import os
import re

import executor
from schemas import TOOLS_OPENAI_FORMAT

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "android_client", "app")
SRC = os.path.join(APP, "src", "main", "java", "com", "example", "voiceassistant")


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def test_no_personal_data_in_android_logs():
    """Caller numbers/names, what the user said and provider error bodies never reach logcat."""
    # Flags the value itself ($number, ${callerName}, ${e.message}); derived, non-personal
    # values such as ${transcript.length} or ${callerName != number} are fine.
    names = r"(?:number|phoneNumber|callerName|callerNumber|transcript|text)"
    pii = re.compile(rf'Log\.[vdiwe]\(.*(?:\${names}\b(?!\.)|\$\{{{names}\}}|\$\{{e\.message\}})')
    offenders = []
    for name in os.listdir(SRC):
        for i, line in enumerate(_read(SRC, name).splitlines(), 1):
            if pii.search(line):
                offenders.append(f"{name}:{i}: {line.strip()}")
    assert not offenders, "\n".join(offenders)


def test_backup_is_off():
    manifest = _read(APP, "src", "main", "AndroidManifest.xml")
    assert 'android:allowBackup="false"' in manifest
    assert 'android:dataExtractionRules="@xml/data_extraction_rules"' in manifest
    rules = _read(APP, "src", "main", "res", "xml", "data_extraction_rules.xml")
    assert rules.count('<exclude domain="sharedpref"') == 2        # cloud backup and device transfer


def test_release_is_not_debug_signed_and_is_shrunk():
    gradle = _read(APP, "build.gradle.kts")
    assert 'signingConfigs.getByName("debug")' not in gradle
    assert "isMinifyEnabled = true" in gradle and "isShrinkResources = true" in gradle
    assert "-keep class ai.onnxruntime.**" in _read(APP, "proguard-rules.pro")


def test_signing_secrets_are_gitignored():
    ignore = _read(ROOT, ".gitignore")
    for entry in ("android_client/keystore.properties", "*.jks", "*.keystore"):
        assert entry in ignore


def test_dead_android_code_removed():
    assert not os.path.exists(os.path.join(SRC, "IncomingCallActivity.kt"))
    main = _read(SRC, "MainActivity.kt")
    assert "testWakeWord" not in main and "//    private fun" not in main


def test_set_reminder_is_gone_and_reminders_are_cannot_do():
    names = {t["function"]["name"] for t in TOOLS_OPENAI_FORMAT}
    assert "set_reminder" not in names
    cannot = next(t["function"]["description"] for t in TOOLS_OPENAI_FORMAT if t["function"]["name"] == "cannot_do")
    assert "reminders" in cannot
    assert "set_reminder" not in executor.DISPATCH
    assert executor.execute({"action": "set_reminder", "params": {"when": "5m", "label": "x"}}) == \
        "Sorry, I can't do that yet."
