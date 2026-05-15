"""py2app build config for the claudeconduct menu bar app.

Build with:
    ./scripts/build_app.sh

This produces dist/claudeconduct.app — a real .app bundle so macOS gives
the menu bar a stable identity for Accessibility / Notifications instead of
showing it as "Python".
"""

from setuptools import setup

APP = ["src/claudeconduct/__main_app__.py"]
DATA_FILES = [
    ("assets", [
        "assets/icon-active.png",
        "assets/icon-empty-template.png",
        "assets/icon-active.icns",
    ]),
]
OPTIONS = {
    "argv_emulation": False,
    "iconfile": "assets/icon-active.icns",
    "plist": {
        "CFBundleName": "claudeconduct",
        "CFBundleDisplayName": "claudeconduct",
        "CFBundleIdentifier": "com.claudeconduct.menubar",
        "CFBundleShortVersionString": "0.1.0",
        "CFBundleVersion": "0.1.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSAppleEventsUsageDescription":
            "claudeconduct uses Apple Events to open the queue database.",
        "NSMicrophoneUsageDescription":
            "claudeconduct plays generated speech through ffplay.",
    },
    "packages": [
        "claudeconduct",
        "rumps",
        "fastapi",
        "uvicorn",
        "httpx",
        "anthropic",
    ],
    "includes": ["pkg_resources"],
}

setup(
    name="claudeconduct",
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
)
