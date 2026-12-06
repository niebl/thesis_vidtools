from Clipping import Clips

from pathlib import Path
import os
import geopandas as gpd
import pandas as pd
from shapely.geometry import shape
import json
import argparse
import traceback
import osmnx
import math, time
from tqdm import tqdm
import argparse

def get_features_along_linestring(
    linestring_geojson: dict,
    buffer_m: float = 50.0,
    tags: dict | None = None,
):
    if tags is None:
        tags = {"highway": ["traffic_signals", "stop", "crossing"]}
    polygon = linestring_to_buffer_polygon(linestring_geojson, buffer_m)
    return osmnx.features_from_polygon(polygon, tags=tags)

def linestring_to_buffer_polygon(linestring_geojson: dict, buffer_m: float = 50.0):
    geom = shape(linestring_geojson)
    if geom.geom_type != "LineString":
        raise ValueError(f"Expected a LineString, got {geom.geom_type}.")

    gdf = gpd.GeoDataFrame(geometry=[geom], crs="EPSG:4326")

    # Project to a local UTM CRS so the buffer distance is in meters.
    # For very long lines spanning multiple UTM zones, consider a custom CRS.
    gdf_proj = gdf.to_crs(gdf.estimate_utm_crs())

    # Buffer and dissolve to a single polygon, then back to WGS84 for OSMnx.
    buffered = gdf_proj.buffer(buffer_m).unary_union
    poly_wgs84 = (
        gpd.GeoSeries([buffered], crs=gdf_proj.crs)
        .to_crs("EPSG:4326")
        .geometry.unary_union
    )
    return poly_wgs84

def _remove_isolated_nodes(G):
    isolated = [n for n in G.nodes if G.degree(n) == 0]
    G.remove_nodes_from(isolated)   
    return G

def drop_service_ways(graph, exclude):
    exclude_access = {
        "private", "destination", "permissive"
    }
    edges = osmnx.graph_to_gdfs(graph, nodes=False, edges=True)
    mask = (
        (edges["highway"] == "service") & edges["service"].isin(exclude)
    )
    mask_private = (edges["access"].isin(exclude_access))
    footways = (edges["foot"].isin({"yes"}) & (edges["cycleway"].isin({"no"}) | edges["foot"].isin({"designated"})))

    drop_edges = pd.concat([edges[mask], edges[mask_private], edges[footways]])

    if len(drop_edges):
        # edges gdf index is (u, v, key) — exactly what remove_edges_from wants
        graph.remove_edges_from(list(drop_edges.index))
        graph = _remove_isolated_nodes(graph)   # clean up nodes left with no edges
    return graph

def main():
    WORKDIR = Path.home() / "Projects/Bike Footage/"
    MAPDATA_LOCATION = WORKDIR / "mapdata"
    GRAPHML_LOCATION = WORKDIR / "mapdata" / "zurich_graph.graphml"
    GRAPHML_LOC_CONSOLIDATED = WORKDIR / "mapdata"
    TOLERANCE = 15

    osmnx.settings.useful_tags_way = [
        "access", "area", "bridge", "est_width", "highway", "junction",
        "landuse", "lanes", "maxspeed", "name", "oneway", "ref", "service",
        "tunnel", "width",                          # defaults
        "bicycle", "cycleway",                      # bike access + on-road infra
        "cycleway:left", "cycleway:right", "cycleway:both",
        "foot", "surface", "smoothness", "lit", "mtb:scale",
    ]

    TOLERANCE_BY_WAY = {
        "motorway": 40,
        "trunk": 35,
        "primary": 30,
        "secondary": 25,
        "tertiary": 18,
        "unclassified": 15,
        "residential": 12,
        "living_street": 10,
        "service": 6,
        "cycleway": 8,
        "path": 4,
        "footway": 8,
        "pedestrian": 8,
        "track": 4,
    }

    EXCLUDE_SERVICE = {
        "parking_aisle", "driveway", "emergency_access", "drive-through",
        "parking", "bus", "alley", "spur", "yard", "private", "parking_aisle, driveway"
    }

    parser = argparse.ArgumentParser(epilog="v{}")
    parser.add_argument("-f", "--force", action="store_true",
            help="force consolidation? (True/False)")
    parser.add_argument("-t", "--tolerance", action='append', nargs=2,
            help="set osmnx consolidation tolerance for highway type (-t [type] [tolerance])")
    parser.add_argument("-x", "--exclude", action='append', nargs='+',
            help="list of service-ways to exclude (* in service=*)")
    parser.add_argument("-m", "--mapdata", action="store", default=MAPDATA_LOCATION,
            help="directory of mapdata .osm files and .graphml files (default: {{workdir}}/mapdata)")

    args = parser.parse_args()

    #override default tolerances if provided
    for t in args.tolerance or []:
        way_type, tol = t
        TOLERANCE_BY_WAY[way_type] = float(tol)

    if args.exclude:
        EXCLUDE_SERVICE = set()
        for exclusions in args.exclude:
            EXCLUDE_SERVICE.update(exclusions)
    

    #look for existing graphml files
    files = os.listdir(args.mapdata)
    highest_indices = {
        "z_cons": 0,
        "m_cons": 0
    }
    for file in files:
        if file.startswith("zurich") and file.endswith(".graphml"):
            if file.startswith("zurich_cons"):
                index = int(file.split("_")[-1].split(".")[0])
                if index > highest_indices["z_cons"]:
                    highest_indices["z_cons"] = index
            #else:
                # unconsolidated
        if file.startswith("muenster") and file.endswith(".graphml"):
            if file.startswith("muenster_cons"):
                index = int(file.split("_")[-1].split(".")[0])
                if index > highest_indices["m_cons"]:
                    highest_indices["m_cons"] = index
            #else:
                # unconsolidated

    zurich_filename = f"zurich_cons_{highest_indices['z_cons'] + 1}.graphml"
    muenster_filename = f"muenster_cons_{highest_indices['m_cons'] + 1}.graphml"

    #write params and tolerances to file for reference
    with open(args.mapdata / "params" / f"{zurich_filename}.txt", "w") as f:
        f.write(str(args))
        f.write("\n")
        f.write("tolerances by waytypes:\n")
        f.write(str(TOLERANCE_BY_WAY))
        f.write("\n")
        f.write("excluded service-ways:\n")
        f.write(str(EXCLUDE_SERVICE))
        f.write("\n")
        f.write("osmnx.settings.useful_tags_way:\n")
        f.write(str(osmnx.settings.useful_tags_way))

    #with open(args.mapdata / "params" / f"{muenster_filename}.txt", "w") as f:
    #    f.write(str(args))


    start = time.time()
    verbose = True
    def log(*args, end="\n", verbose=verbose):
        current = time.time()
        runtime = math.floor( (current - start) * 1000 )
        runtime = str(f"{runtime:,d}").rjust(13," ") + "ms"

        if verbose: print(runtime, *args, end=end)

    #presupposes clip_trajectories.py output
    #also requires pre-filtered osm data 
    log("- loading clip data...")

    clips = WORKDIR / "clips_zurich/clips_for_turn_analysis.json"
        
    clips = Clips.from_file(clips, verbose=True)
    log("- relinking clip data...")
    clips.build_parent_tree()
    try:
        clips.relink(verbose=True)
    except Exception as e:
        print(f"Error relinking clips. tracks and videos will not be usable: {e}")
        clips.tracks = []

    # load OSM graph
    graph = None
    if os.path.isfile(str(GRAPHML_LOCATION)):
        log("- loading graph from file...")
        graph = osmnx.io.load_graphml(filepath=GRAPHML_LOCATION)
        log(f"      Graph: {len(graph.nodes)} nodes, {len(graph.edges)} edges")
    else:
        log("- building graph from osm data...")
        graph = osmnx.graph_from_xml(args.mapdata / "zurich_highways.osm")
        log(f"      Graph: {len(graph.nodes)} nodes, {len(graph.edges)} edges")

        log("- saving graph...")
        osmnx.io.save_graphml(graph, filepath=GRAPHML_LOCATION)

    #log("- saving graph nodes and edges for viewing...")
    #nodes, edges = osmnx.graph_to_gdfs(graph, nodes=True, edges=True)
    #nodes = nodes.explore()
    #edges = edges.explore()
    #nodes.save("nodes.html")
    #edges.save("edges.html")

    #graphml_consolidated_file = GRAPHML_LOC_CONSOLIDATED / f"zurich_dynamic_consolidation.graphml"
    graphml_consolidated_file = GRAPHML_LOC_CONSOLIDATED / f"{zurich_filename}"

    DEFAULT = 12
    graph_cons = None
    if os.path.isfile((str(graphml_consolidated_file))):
        log("- loading consolidated graph from file...")
        graph_cons = osmnx.io.load_graphml(filepath=graphml_consolidated_file)
    else:
        log("- assigning per-node tolerances...")
        tolerances = {}
        for node in graph.nodes:
            way_types = []
            for _, _, _, edge_data in graph.edges(node, keys=True, data=True):
                way = edge_data.get("highway")
                if way is None:
                    continue
                way_types.extend(way if isinstance(way, list) else [way])

            if way_types:
                tolerances[node] = max(
                    TOLERANCE_BY_WAY.get(w, DEFAULT) for w in way_types
                )
            else:
                tolerances[node] = DEFAULT

        log("- projecting graph to meter-based CRS...")
        graph = osmnx.project_graph(graph)

        
        log("- dropping irrelevant serviceways...")
        graph = drop_service_ways(graph, EXCLUDE_SERVICE)
        log(f"      Graph: {len(graph.nodes)} nodes, {len(graph.edges)} edges")

        log("- consolidating intersections...")
        graph_cons = osmnx.consolidate_intersections(
            graph, 
            tolerance=tolerances, 
            rebuild_graph=True,
            max_length=40,
            #dead_ends=False,
            )

        log("- reprojecting graph_cons back...")
        graph_cons = osmnx.project_graph(graph_cons, to_latlong=True)
        graph = osmnx.project_graph(graph, to_latlong=True)

        log("- saving consolidated graph...")
        osmnx.io.save_graphml(graph_cons, filepath=graphml_consolidated_file)

        log("- saving graphs to files...")
        nodes_cons, edges_cons = osmnx.graph_to_gdfs(graph_cons, nodes=True, edges=True)
        nodes_cons.to_file(WORKDIR / "mapdata" / f"nodes_{Path(graphml_consolidated_file).stem}.geojson", driver="GeoJSON")
        edges_cons.to_file(WORKDIR / "mapdata" / f"edges_{Path(graphml_consolidated_file).stem}.geojson", driver="GeoJSON")

    #print(f"Intersections found: {len(intersections)}")
    #print(intersections[["x", "y", "street_count"]].head())

    #clips.clips = clips.clips[0:60]

    #set clip intersection graphs
    log("- setting clip intersection graphs...")
    for clip in tqdm(clips.clips, disable=not verbose):
        #log(f"\033[K- Setting intersection graphs for clip \"{clip.oid}\"", end="\r")
        try:
            clip.set_intersection_graphs(
                graph=graph,
                consolidated=graph_cons
            )
        except Exception as e:
            print(f"Error setting intersection graphs for clip \"{clip.oid}\": {e}")
            traceback.print_exc()
    log(" ")
    log("   - infer node at turn for clips...")
    for clip in tqdm(clips.clips, disable=not verbose):
        try:
            clip.get_turn_intersection(
                window_size=7, angle_threshold=30, min_velocity=6
            )
        except Exception as e:
            log(f"! Error inferring turn node for clip \"{clip.oid}\": {e}")
            traceback.print_exc()
            print(clip.oid)
            #exit()

    #count clips where intersection graph is None
    n_none = sum(1 for clip in clips.clips if clip.intersection_graph is None)
    if n_none > 0:
        log(f"! {n_none} clips have no consolidated intersection graph.", verbose=True)
    n_none = sum(1 for clip in clips.clips if clip.consolidated_graph is None)
    if n_none > 0:
        log(f"! {n_none} clips have no intersection graph.", verbose=True)

    verbose = False
    log("- finished setting clip intersection graphs!")
    log("- detect viable turns in clips...")
    for clip in tqdm(clips.clips, disable=not verbose):
        try:
            clip.infer_turn_direction(window_size=7, angle_threshold=30, min_velocity=6)
        except Exception as e:
            log(f"! Error detecting turns for clip \"{clip.oid}\": {e}")
            traceback.print_exc()

    log("- getting intersection intensities for clips...")
    failed_clips = []
    for clip in tqdm(clips.clips, disable=not verbose):
        try:
            clip.infer_intensity(window_size=7, angle_threshold=30, min_velocity=6)
        except Exception as e:
            log(f"! Error getting intersection intensity for clip \"{clip.oid}\": {e}")
            failed_clips.append(clip.oid)
            traceback.print_exc()
    if len(failed_clips) > 0:
        log(f"- {len(failed_clips)} clips failed to get intersection intensity: {failed_clips}", verbose=True)

    log("- getting leg counts for clips...")
    for clip in tqdm(clips.clips, disable=not verbose):
        try:
            #this fails when no turn is detected
            intersection = clip.get_turn_intersection(
                    window_size=7, angle_threshold=30, min_velocity=6
                )
            legs = intersection.leg_count() if intersection else None
            clip.observations["leg_count"] = legs
        except Exception as e:
            log(f"! Error getting leg count for clip \"{clip.oid}\": {e}")
            traceback.print_exc()

    log("- saving observations csv")
    clip_observations = clips.to_csv()
    output_path = Path(clips.workdir) / f"clips_turns_obs{Path(zurich_filename).stem}.csv"
    with open(output_path,"w",encoding="utf-8") as f:
        f.write(clip_observations)    

    log("- saving geojsons by day")
    dates = set()
    for clip in clips.clips:
        try:
            try:
                if not clip.validate():
                    continue
            except Exception as e:
                log(f"! Error validating clip \"{clip.oid}\": {e}")
                print(e)
                continue
            date = clip.get_date()
            if date:
                dates.add(date)
        except Exception as e:
            traceback.print_exc()
            print(e)
    
    n_clips = 0

    for day in dates:
        output_path = Path(clips.workdir) / "clip_tracks" / f"clips_turns_{day}.geojson"
        #output_path = Path.home() / f"cloud/sciebo/Studium/0_Masterarbeit/gis/zurich/tracks_days/clips_{day}.geojson"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        log(f"      {output_path}")
        feature_collection = clips.geometry_geojson(
            lambda c: c.get_date() == day,
            human_readable=True, skip_empty=True
            )
        n_clips += len(feature_collection["features"])
        with open(output_path, "w") as f:
            json.dump(feature_collection, f)

    #log("- writing clips json")
    #clips.save_clip_data(Path.home() / "Projects/Bike Footage/clips_zurich/clips_turns.json")

if __name__ == "__main__":
    main()