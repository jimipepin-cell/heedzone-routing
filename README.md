# heedzone-routing

Routing data for the Heedzone app, built every month from OpenStreetMap (Brazil, Colombia) with Valhalla.
The app downloads the cells of its area and computes routes on the phone: no routing server, no trip sent anywhere.

Data © OpenStreetMap contributors, available under the Open Database License (ODbL).

## Coverage zones (`sectors/`)

Network-coverage zones of every country of the Americas for the Heedzone server: administrative boundaries with
their population, published as the release `sectors` (manifest.json + one file per country). Built every three months.

- Boundaries: geoBoundaries gbOpen (www.geoboundaries.org), licence of each source listed in manifest.json;
  United States and Puerto Rico: US Census cartographic boundaries (public domain).
- Population: WorldPop 2020, 1 km, UN-adjusted (www.worldpop.org, CC BY 4.0); United States and Puerto Rico:
  US Census ACS 5-year (public domain).
