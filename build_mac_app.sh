#!/bin/bash
# Build a lightweight native macOS .app bundle pointing to this project's .venv
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="InkGuard-CMYK.app"
APP_DIR="$DIR/$APP_NAME"

rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

cat > "$APP_DIR/Contents/Info.plist" << 'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>InkGuard-CMYK</string>
    <key>CFBundleDisplayName</key>
    <string>InkGuard-CMYK</string>
    <key>CFBundleIdentifier</key>
    <string>com.inkguard.cmyk</string>
    <key>CFBundleVersion</key>
    <string>1.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleExecutable</key>
    <string>InkGuard-CMYK</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

cat > "$APP_DIR/Contents/MacOS/InkGuard-CMYK" << LAUNCHER
#!/bin/bash
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:\$PATH"
cd "$DIR"
exec "$DIR/.venv/bin/python" -m inkguard.gui "\$@"
LAUNCHER

chmod +x "$APP_DIR/Contents/MacOS/InkGuard-CMYK"
echo "Created macOS App Bundle: $APP_DIR"
