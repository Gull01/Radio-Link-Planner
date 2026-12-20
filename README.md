# Radio Link Planner

**A web GIS tool for planning point to point wireless links: place towers, check terrain line of sight and Fresnel clearance, and estimate signal quality.**

Live demo: https://radio-link-planner-blue.vercel.app/

I built this out of day to day work in telecom network planning. Before installing a radio link between two sites, you need to know whether the terrain between them blocks the signal and roughly how strong the link will be. This tool does that check in the browser, so a planner can test many candidate links quickly without desktop RF software.

## What it does

- **Place towers and connect them** on an interactive map, with custom tower heights
- **Terrain profile** between any two towers, sampled from the [Open-Elevation](https://open-elevation.com/) API
- **Line of sight check** that compares the straight line between the two antenna tops with the ground profile and reports the minimum clearance and where the path is blocked
- **Fresnel zone check** that requires at least 60% of the first Fresnel zone to be clear, the usual rule of thumb for reliable links (default frequency 2.4 GHz)
- **Signal estimate** using the ITU-R P.525 free space path loss model, `FSPL(dB) = 20 log10(d) + 20 log10(f) + 32.44`, with transmit power, antenna gains and a penalty for obstructed paths, mapped to a 0 to 100% link quality score
- **Projects**: save and reopen planning projects with their towers (POIs) and links
- **User accounts** with email verification and JWT authentication
- **PDF report export** of a link plan
- **Built-in assistant** powered by Google Gemini, called through the backend so the API key never reaches the browser

## How the link check works

```mermaid
flowchart LR
  A[Tower A + height] --> P[Backend /api/profile]
  B[Tower B + height] --> P
  P --> C[Source picker]
  C --> T[Best terrain data, sampled at its own spacing]
  T --> L[Line of sight vs terrain]
  L --> F[60% first Fresnel zone clearance]
  F --> S[FSPL signal estimate and quality score]
```

### Terrain data

The backend picks the best elevation data it has for every point of a link and reports which one it used. The profile panel shows it as "Terrain: ...".

| Priority | Source | Resolution | Coverage |
|---|---|---|---|
| 1 | Google GEM-15: surface model (DSM) and bare ground (DTM), from 2022 to 2024 stereo imagery | 15 m | Most of the world (not Russia, China, Mongolia; no data over water, snow and ice) |
| 2 | Copernicus GLO-30 surface model (DSM), read from the free Cloud Optimized GeoTIFFs on AWS Open Data | 30 m | Worldwide, fills GEM-15 gaps |
| 3 | Open-Elevation API (mostly SRTM) | 30 to 90 m | Worldwide, last resort |

A surface model is used for line of sight on purpose: it includes buildings and trees, which are what block radio links. Where GEM-15 is available the app also gets the bare ground, so the profile chart shows ground in brown and buildings and trees on top in green, and says whether a link is blocked by terrain or by buildings/trees. Tower bases are placed on the bare ground.

Profiles are sampled at the data's own spacing (every 15 m on GEM-15, up to 1,500 points). Only the small blocks of each tile under the link are read, and results are cached. If a point has no data in one source, the next source fills it. If the backend is not reachable, the app falls back to the old Open-Elevation lookup in the browser.

GEM-15 elevation data is produced by Google and licensed CC BY 4.0. Copernicus DEM data is provided under the Copernicus DEM licence.

Planned next: national lidar at 1 m (USGS 3DEP for the USA and European countries) ahead of GEM-15, chosen automatically by location.

Endpoints:

- `GET /api/profile?lat1=..&lon1=..&lat2=..&lon2=..` returns the profile points, the source, the sample spacing and whether a fallback was used
- `GET /api/elevation?lat=..&lon=..` returns the ground height at one point

Tests for the terrain module use small local tiles, so they run without internet: `cd backend && python -m pytest -q`

## Tech stack

| Part | Technology |
|---|---|
| Frontend | Angular 20, TypeScript, Leaflet, jsPDF, html2canvas |
| Backend | Python, Flask, Flask-SQLAlchemy, PyJWT, Flask-Mail |
| Database | SQLite locally, PostgreSQL in production |
| Elevation | Open-Elevation API |
| Assistant | Google Gemini via a backend proxy |
| Hosting | Frontend on Vercel, backend deployable with the included Dockerfile, Procfile or `render.yaml` |

## Run it locally

You need Node.js 18+, Python 3.10+ and the Angular CLI (`npm install -g @angular/cli`).

**Backend**

```bash
git clone https://github.com/Gull01/Radio-Link-Planner.git
cd Radio-Link-Planner/backend
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Set these environment variables (or put them in `backend/.env`):

- `SECRET_KEY`: any long random string, used to sign login tokens
- `DATABASE_URL`: optional PostgreSQL connection string; without it the app uses a local SQLite file
- `GEMINI_API_KEY`: optional, only needed for the assistant
- `MAIL_*`: optional, only needed for email verification (see [EMAIL_VERIFICATION_SETUP.md](EMAIL_VERIFICATION_SETUP.md))

**Frontend**

```bash
cd ..
npm install
npm start
```

Then open http://localhost:4200.

## Project structure

```text
src/app/components/   map, project manager, chat, login, profile, tabs
src/app/services/     elevation, GIS calculations, projects, auth, PDF export
backend/              Flask API, database models, Dockerfile
```

More detail on specific parts: [AUTHENTICATION.md](AUTHENTICATION.md), [BACKEND_INTEGRATION.md](BACKEND_INTEGRATION.md), [CHATBOT_SETUP.md](CHATBOT_SETUP.md).

## Limitations

- The line of sight check does not yet include Earth curvature or atmospheric refraction (the k factor), so it is optimistic on long links of more than roughly 10 to 15 km.
- Transmit power and antenna gains use fixed defaults (20 dBm, 15 dBi each side) rather than per-device settings.
- Terrain comes from a public elevation service, so accuracy depends on that DEM, and buildings and trees are not included.

## Author

Gul Nawaz, GIS specialist working in FTTx and wireless network planning. [gulnawaz.dev](https://gulnawaz.dev)

## License

MIT
