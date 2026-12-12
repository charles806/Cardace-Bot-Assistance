# CardAce Physical iPhone Device-Host Requirements & Setup

## Current Hardware Status (Windows 11 Pro Host)

- **Available hardware:** Dell Latitude 5400 (Windows 11 Pro), Samsung Galaxy A16 5G.
- **Unavailable hardware:** Physical iPhone, Mac computer (macOS + Xcode).
- **Status:** Physical iPhone automation and live CardAce iOS workflow verification are **BLOCKED** pending access to a Mac with Xcode and a physical iPhone connected over USB/local network. Android automation is intentionally **not** substituted for iOS.

## Architecture Separation

Vercel runs the stateless FastAPI coordinator (`api/index.py`) and communicates over HTTPS with the standalone device-host service (`app/device_host/server.py`) running on the Mac attached to the physical iPhone:

```text
Telegram -> Vercel (api/index.py) -> Neon PostgreSQL
                  |
                  +--> HTTPS (Bearer DEVICE_HOST_TOKEN) --> Mac Device Host (app.device_host.server)
                                                              |
                                                              +--> Appium 2 + XCUITest / WebDriverAgent (port 8100)
                                                                     |
                                                                     +--> USB Physical iPhone (CardAce app)
```

## Required Hardware & Software (Mac Host)

1. **Mac computer** running macOS compatible with current Xcode.
2. **Physical iPhone** with CardAce installed, Developer Mode enabled, and trusted via USB cable.
3. **Xcode + Apple Developer signing profile** to build and sign Facebook/Appium `WebDriverAgentRunner` onto the physical iPhone.
4. **Node.js + Appium 2 + XCUITest driver**:
   ```sh
   npm install -g appium
   appium driver install xcuitest
   appium --port 4723
   ```
5. **Run the standalone CardAce Device Host on the Mac**:
   ```sh
   export DEVICE_HOST_TOKEN="<strong-random-token>"
   export APPIUM_URL="http://127.0.0.1:4723"
   export IOS_DEVICE_UDID="<iphone-udid>"
   export CARDACE_BUNDLE_ID="<cardace-ios-bundle-id>"
   python3.14 -m app.device_host.server --host 0.0.0.0 --port 8765
   ```
6. **Expose securely to Vercel** (Cloudflare Tunnel / Tailscale Funnel / reverse proxy HTTPS) and set `DEVICE_HOST_URL` + `DEVICE_HOST_TOKEN` in Vercel Environment Variables.
