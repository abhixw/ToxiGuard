# Legacy: RoboticNose

`RoboticNose/` is the team's earlier hackathon project (Hackademia 2025, "NAKSHATRA"),
kept here for reference only. ToxiGuard does not import or run anything from it.

What it contains:
- `flask_server.py`: Flask API that classified one set of readings as SAFE / NOT_SAFE
- `flaskserver_backup.py`: older copy of the same server
- `simple_gas_safety_model.pkl`, `simple_scaler.pkl`: its model (needs scikit-learn 1.7.1)
- `web.cpp`: empty (the ESP32 code was never uploaded)

Everything it did is covered in ToxiGuard: the gateway engine replaces the Flask
server, and ToxiGuard never shows SAFE when no data arrives (RoboticNose did).
