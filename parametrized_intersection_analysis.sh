#!/bin/bash
source venv/bin/activate

echo "presupposes ../mapdata/muenster.osm.pbf and ../mapdata/zurich.osm.pbf"

osmium tags-filter ../mapdata/zurich.osm.pbf \
  w/highway=motorway,trunk,primary,secondary,tertiary,unclassified,residential,service,living_street,cycleway,path,pedestrian,track \
  --overwrite -o ../mapdata/zurich_highways.osm.pbf
osmium cat ../mapdata/zurich_highways.osm.pbf -o ../mapdata/zurich_highways.osm

osmium tags-filter ../mapdata/muenster.osm.pbf \
  w/highway=motorway,trunk,primary,secondary,tertiary,unclassified,residential,service,living_street,cycleway,path,pedestrian,track \
  --overwrite -o ../mapdata/muenster_highways.osm.pbf
osmium cat ../mapdata/muenster_highways.osm.pbf -o ../mapdata/muenster.osm

python fetch_intersection_data.py -f \
    -t motorway 28 -t trunk 26 -t primary 22 -t secondary 17 -t tertiary 14 \
    -t unclassified 10 -t residential 10 -t service 10 -t living_street 8 \
    -t cycleway 6 -t path 4 -t pedestrian 2 -t track 1 \

