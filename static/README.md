# Stock Screener – gratis Android-webapp

En første prototype til aktiescreening med historiske kursdata fra Yahoo Finance via Python-pakken `yfinance`.

## Funktioner i denne version
- Henter op til 60 tickers pr. forespørgsel.
- Kursafkast for 1 uge, 1 måned og 3 måneder.
- RSI(14), 50- og 200-dages glidende gennemsnit.
- Relativ volumen.
- En foreløbig momentumscore fra 0–100.
- Egne tickers og lokal watchlist i browseren.
- PWA-manifest og service worker, så appen kan installeres på Android.

## Vigtigt om data
- Yahoo Finance-data kan være forsinkede, ufuldstændige eller midlertidigt utilgængelige.
- `yfinance` er et uofficielt Python-bibliotek og ikke en officiel Yahoo Finance API.
- Fundamentale nøgletal er bevidst ikke med i første prototype, fordi dækningen varierer og skal valideres.
- Scoren er et screeningsværktøj, ikke en købsanbefaling.
- Gratis hosting kan gå i dvale og have begrænset kapacitet. Første hentning efter dvale kan tage længere tid.
- Appen gemmer watchlist lokalt i browseren. Rydning af browserdata kan slette listen.

## Sådan får du den online – primært fra Android

Du skal bruge en gratis GitHub-konto og en gratis Render-konto.

1. Pak ZIP-filen ud på telefonen.
2. Åbn GitHub i Chrome og opret et nyt repository, fx `stock-screener`.
3. Upload filerne og mappen `static` fra den udpakkede projektmappe. GitHub-websiden kan bruges til filupload; hvis mobilvisningen er besværlig, vælg "Desktopwebsite" i Chrome eller brug en computer.
4. Opret en konto på Render og vælg **New + → Blueprint**.
5. Forbind GitHub og vælg repository'et. Render læser `render.yaml` og opretter webservicen.
6. Når deploy er færdig, åbner du den Render-adresse, du får tildelt.
7. I Chrome: menuen ⋮ → **Føj til startskærm** eller **Installer app**.

## Lokal test (valgfrit, lettest på computer)
```bash
pip install -r requirements.txt
uvicorn app:app --reload
```
Åbn derefter `http://127.0.0.1:8000`.

## Ticker-eksempler
- USA: `NVDA`, `PLTR`, `RKLB`, `IONQ`
- Danmark: `NOVO-B.CO`, `VWS.CO`, `NKT.CO`
- Sverige: Yahoo Finance-tickere bruger ofte `.ST`
- Tyskland: Yahoo Finance-tickere bruger ofte `.DE`

## Næste udviklingstrin
1. Mere robust fejlhåndtering og datakvalitetsmarkering.
2. Separate profiler: Momentum & Growth, AI/Tech, Value/Dividend.
3. Fundamentale nøgletal med tydelig markering af manglende data.
4. Backtesting med historiske universer og realistiske handelsomkostninger.
