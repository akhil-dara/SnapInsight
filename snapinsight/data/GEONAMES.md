# Offline place names (GeoNames)

`places_geonames.tsv.gz` lists 172,450 populated places and sections of places with 1,000 or more people:
name, latitude, longitude, GeoNames feature code, country code, state or province, population.
SnapInsight uses it to name the places of a case without contacting any server (`snapinsight/gazetteer.py`).

- Source: GeoNames, https://www.geonames.org — `cities1000.zip` and `admin1CodesASCII.txt` from
  https://download.geonames.org/export/dump/, downloaded 2026-12-19.
  SHA-256 `cities1000.zip` 9f8bfd70589983cd888d93e52d2847afed40d2e7a8e711b7958368df7a3b73cc,
  `admin1CodesASCII.txt` f8f097f17c62ce2d751a235be3cae5ca5d099c5794d8eab3afb0385f08f05813.
- Licence: Creative Commons Attribution 4.0 (https://creativecommons.org/licenses/by/4.0/). The data was
  reduced to the columns above; nothing else was changed.
- Rebuild with: `python tools/build_gazetteer.py cities1000.zip admin1CodesASCII.txt`
