if __package__:
    from .Bookmarks import Bookmarks, Bookmark
    from .Trajectory import *
    from .Detections import ClipDetections, DetectionFrame, Detection
    from .Intersection import *
else:
    from Bookmarks import Bookmarks, Bookmark
    from Trajectory import *
    from Detections import ClipDetections, DetectionFrame, Detection
    from Intersection import *

from pathlib import Path
import av
import cv2
import subprocess
from datetime import datetime as dt
from datetime import date
from math import atan2, cos, degrees, radians, sin

import geopandas as gpd
import pandas as pd
from shapely.geometry import shape
import shapely
import osmnx
import pyproj
import numpy as np

class Clip(Trajectory):
    DEFAULT_WORKDIR = Path.home() / "Videos/clips"
    def __init__(
            self, 
            start:Bookmark, 
            end:Bookmark, 
            workdir:Path=None, 
            videoclip=None, 
            geometry:list=None,
            observations:dict=False, 
            discard=False, 
            uncertain=False,
            parent=None,
            oid:str=None,
            intersection:Intersection=None,
            clip_detections:ClipDetections=None,
            intersection_graph:osmnx.graph=None,
            consolidated_graph:osmnx.graph=None,
        ):
        super().__init__(workdir=workdir, parent=parent, oid=oid, items_attribute="geometry")
        self.start = start
        self.end = end
        self.files = [start.path]
        #add second file if clip spans 2
        self.files.append(end.path) if end.path != start.path else None
        self.videoclip = videoclip or ""
        self.geometry = geometry
        self.observations = observations or {"turn_direction": None, "intensity": None, "intersection_legs": None}
        self.discard = discard
        self.uncertain = uncertain
        self.clip_detections = clip_detections or ClipDetections(self)
        self.intersection = None
        self.intersection_graph = intersection_graph
        self.consolidated_graph = consolidated_graph

    @classmethod
    def from_dict(cls, data):
        data["start"] = Bookmark.from_dict(data["start"])
        data["end"] = Bookmark.from_dict(data["end"])
        #restore clip_detections
        obj = cls._from_dict(data)
        if "clip_detections" in data:
            obj.clip_detections = ClipDetections.from_dict(data["clip_detections"])
            obj.clip_detections.parent = obj
        return obj

    def to_dict(self):
        data = self._to_dict(exclude_keys=[
            "files",
            "parent",
            "workdir",
            "verbose",
            'intersection_graph',
            'consolidated_graph',
            'intersection'
        ])
        return data

    def to_csv_row(self, keys: list=None, delimiter: str=";"):
        osmid_originals = (
            self.intersection.get_osmid_originals()
            if self.intersection
            else None
        )

        if osmid_originals is None:
            osmid_originals = "NA"
        elif isinstance(osmid_originals, (list, tuple, set)):
            osmid_originals = ",".join(str(value) for value in osmid_originals)
        else:
            osmid_originals = str(osmid_originals)

        row_data = {
            "clip_name": self.clip_name(),
            "oid": self.oid,
            "intersection_id": self.intersection.node_id if self.intersection else "NA",
            "osmid_original": osmid_originals,
            "clip_id": self.oid,
            "start_file": Path(self.start.path),
            "start_pos": self.start.pos,
            "end_file": Path(self.end.path),
            "end_pos": self.end.pos,
            "duration": self.get_duration(),
            "turn_direction": self.observations.get("turn_direction"),
            "intensity": self.observations.get("intensity"),
            "intersection_legs": self.observations.get("leg_count"),
            "discard": self.discard,
            "uncertain": self.uncertain,
            "videoclip": self.videoclip,
            "osm_link": self.get_osm_link() or "NA"
        }
        row = []
        for key in keys or row_data.keys():
            row.append(str(row_data.get(key, "NA")))
        return delimiter.join(row)

    def has_bookmarks(self):
        return (type(self.start) == Bookmark and type(self.end) == Bookmark)

    def clip_name(self):
        start = int(self.start.pos * 1000)/1000
        return f"{Path(self.start.path).stem}_at_{start:.3f}s.mp4"

    def render_bounding_boxes(self, output_dir=None, verbose=False):
        if not self.clip_detections.detection_frames:
            print(f"no detections for clip {self.clip_name()}")
            return
        output_dir = Path(output_dir) if output_dir else (
            Path(self.workdir) / "clips_zurich" / "detections" / self.clip_name().replace(".mp4", "")
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        frames = self.clip_to_frames()
        frames = self.clip_detections.render_detections(frames=frames, output_dir=output_dir, save=False)

        #combine frames into video

        # Get dimensions and fps from the first frame (or your own values)
        height, width, _ = frames[0].shape
        fps = 29.97
        output = output_dir / f"{self.clip_name().replace('.mp4', '_bbox.mp4')}"

        # Build ffmpeg command
        ffmpeg_cmd = [
            'ffmpeg',
            '-y',                     # overwrite output file
            '-f', 'rawvideo',         # input format: raw video
            '-vcodec', 'rawvideo',    # input codec: raw video
            '-s', f'{width}x{height}',# frame size
            '-pix_fmt', 'bgr24',      # pixel format (OpenCV frames are BGR)
            '-r', str(fps),           # input frame rate
            '-i', '-',                # read from stdin
            '-c:v', 'libx264',        # output codec (H.264)
            '-pix_fmt', 'yuv420p',    # output pixel format (compatible with most players)
            '-preset', 'fast',        # encoding speed
            '-crf', '23',             # quality (lower = better, 18–28 is typical)
            str(output)
        ]

        # Start ffmpeg process
        process = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=10**8  # large buffer for performance
        )

        # Write each frame to ffmpeg's stdin
        try:
            for frame in frames:
                # Ensure frame is contiguous and in uint8
                frame = np.ascontiguousarray(frame, dtype=np.uint8)
                process.stdin.write(frame.tobytes())
        except BrokenPipeError:
            # ffmpeg may exit early if there's an error
            pass
        finally:
            process.stdin.close()

        # Wait for ffmpeg to finish and capture any error messages
        stderr = process.stderr.read()
        process.wait()

        if process.returncode != 0:
            print("ffmpeg failed with error:")
            print(stderr.decode())
        else:
            self.log("Video created successfully.")

    def render_pixelated_detections(self, frames=None, output_dir=None, verbose=False):
        if not self.clip_detections.detection_frames:
            print(f"no detections for clip {self.clip_name()}")
            return
        output_dir = Path(output_dir) if output_dir else (
            Path(self.workdir) / "clips_zurich" / "detections" / self.clip_name().replace(".mp4", "")
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        frames = self.clip_to_frames()
        frames = self.clip_detections.render_pixelated_detections(frames=frames, output_dir=output_dir, save=False)

        #combine frames into video

        # Get dimensions and fps from the first frame (or your own values)
        height, width, _ = frames[0].shape
        fps = 29.97
        output = output_dir / f"{self.clip_name().replace('.mp4', '_bbox.mp4')}"

        # Build ffmpeg command
        ffmpeg_cmd = [
            'ffmpeg',
            '-y',                     # overwrite output file
            '-f', 'rawvideo',         # input format: raw video
            '-vcodec', 'rawvideo',    # input codec: raw video
            '-s', f'{width}x{height}',# frame size
            '-pix_fmt', 'bgr24',      # pixel format (OpenCV frames are BGR)
            '-r', str(fps),           # input frame rate
            '-i', '-',                # read from stdin
            '-c:v', 'libx264',        # output codec (H.264)
            '-pix_fmt', 'yuv420p',    # output pixel format (compatible with most players)
            '-preset', 'fast',        # encoding speed
            '-crf', '23',             # quality (lower = better, 18–28 is typical)
            str(output)
        ]

        # Start ffmpeg process
        process = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=10**8  # large buffer for performance
        )

        # Write each frame to ffmpeg's stdin
        try:
            for frame in frames:
                # Ensure frame is contiguous and in uint8
                frame = np.ascontiguousarray(frame, dtype=np.uint8)
                process.stdin.write(frame.tobytes())
        except BrokenPipeError:
            # ffmpeg may exit early if there's an error
            pass
        finally:
            process.stdin.close()

        # Wait for ffmpeg to finish and capture any error messages
        stderr = process.stderr.read()
        process.wait()

        if process.returncode != 0:
            print("ffmpeg failed with error:")
            print(stderr.decode())
        else:
            self.log("Video created successfully.")

    def render_clip(self, output_path=None):
        source = list(map(lambda c: Path(c), self.files))
        start = int(self.start.pos * 1000)/1000
        output = Path(output_path) if output_path else (
            Path(self.workdir) / self.clip_name()
        )
        if output.exists():
            print(f"skipping {str(output)}. already exists")
            self.videoclip = output
            return output
        output.parent.mkdir(parents=True, exist_ok=True)

        if len(source) > 1:
            duration = int(self.get_duration() * 1000)/1000
            vid1 = source[0]
            vid2 = source[1]
            filter_complex = f"[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[midv][mida];[midv]trim=start={start}:duration={duration},setpts=PTS-STARTPTS[outv];[mida]atrim=start={start}:duration={duration},asetpts=PTS-STARTPTS[outa]"
            command = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", str(vid1),
                "-i", str(vid2),
                "-filter_complex", filter_complex,
                "-map", "[outv]", "-map", "[outa]",
                "-c:v", "libx264", "-c:a", "aac",
                "-movflags", "+faststart",
                str(output)
            ]
            subprocess.run(command, check=True)
        
        else:
            command = [
                "ffmpeg", "-hide_banner", "-y",
                "-ss", str(start),
                "-i", str(source[0]),
                "-t", str(self.end.pos - start),
                "-c:v", "libx264",
                "-c:a", "aac",
                str(output),
            ]
            subprocess.run(command, check=True)
        self.videoclip = output
        return output

    def clip_to_frames(self):
        video = cv2.VideoCapture(self.videoclip)
        ok, frame = video.read()
        count = 0
        frames = []
        while ok:
            #cv2.imwrite("frame%04d.jpg".format(count), frame)
            #print('WRITTEN FRAME:',count)
            frames.append(frame)
            count+=1
            ok, frame = video.read()
        print(video)
        video.release()
        return frames

    def get_duration(self):
        if self.start.path == self.end.path:
            return self.end.pos - self.start.pos
        else:
            # get video duration of start file
            start_file = av.open(self.start.path)
            start_duration = start_file.duration / av.time_base
            start_file.close() 
            trailing_duration = start_duration - self.start.pos
            leading_duration = self.end.pos
            return trailing_duration + leading_duration
            return None

    def video_infos(self, video, human_readable=False):
        return {
                "name": video.path.name,
                "f_ts": self.unix_to_iso(video.get_file_timestamp()) if human_readable else video.get_file_timestamp(),
                "ts": self.unix_to_iso(video.get_timestamp()) if human_readable else video.get_timestamp(),
                "offset": video.get_offset()
            }

    def run_detections(self, frames=None, verbose=False, force=False):
        detections = self.clip_detections.run_detections(frames=frames, verbose=verbose, force=force)
        return detections

    def render_detections(self, frames=None, output_dir=None):
        return self.clip_detections.render_detections(frames=frames, output_dir=output_dir)

    def validate(self):
        try:
            same_dir = Path(self.start.path).parent == Path(self.end.path).parent
            if not same_dir:
                raise Exception(f"clip invalid, not same dir {self}")
            files= sorted(Path(self.start.path).parent.glob("*"))
            start_index = files.index(Path(self.start.path))
            end_index = files.index(Path(self.end.path))
            direct_follow = abs(end_index - start_index) <= 1
            if not same_dir:
                raise Exception("clip invalid, direct follow not fulfilled {self}")
            duration_ok = self.get_duration() < 120
            if not same_dir:
                raise Exception("clip invalid, duration not okay {self}")

            return same_dir and direct_follow and duration_ok and self.has_bookmarks()
        except Exception as e: 
            print("clip invalid", e)
    
    def get_osm_link(self):
        if self.intersection:
            return self.intersection.get_osm_coords_link()
        else:
            #centroid of trajectory
            coords = [(point["lon"], point["lat"]) for point in self.geometry if point.get("lon") is not None and point.get("lat") is not None]
            if not coords:
                return None
            centroid = shapely.geometry.MultiPoint(coords).centroid
            return f"https://www.openstreetmap.org/?mlat={centroid.y}&mlon={centroid.x}&zoom=18"
        return None

    def unix_to_iso(self, ts):
        if not isinstance(ts,dt):
            return dt.fromtimestamp(float(ts)).isoformat()
        else:
            ts.isoformat()

    def get_date(self):
        if self.parent.tracks:
            track = self.parent.get_track_for_clip(self)
            if track is not None:
                video_start = track.get_video_by_title(Path(self.start.path).stem)
                return date.fromtimestamp(video_start.get_file_timestamp())
            else: return None
        else:
            #get date from start bookmark
            return self.start.get_date()

    def get_turn_intersection(self, turn_events=None, angle_threshold=20, min_velocity=5, window_size=7):
        # decides on the relevant intersection for a turn event
        intersection = None

        #at a turn
        self.moving_window_heading_change(window_size=window_size)
        turn_events = turn_events or self.detect_turns(
            angle_threshold=angle_threshold, min_velocity=min_velocity
        )
        event_changes = [
            max(event, key=lambda point: abs(point["angle_change"]))["angle_change"]
            for event in turn_events
        ]
        if turn_events and not (
                len(event_changes) > 1 and 
                abs(sum(event_changes)) <= max(angle_threshold, 30)
            ):

            candidates = []
            for event in turn_events:
                turning_point = max(
                    event,
                    key=lambda point: abs(point.get("angle_change", 0)),
                )
                poi = shape({
                    "type": "Point",
                    "coordinates": (turning_point["lon"], turning_point["lat"]),
                })
                candidates.append({
                    "turning_point": turning_point,
                    "poi": poi,
                    "legs": None #not needed here yet
                })
                
            closest_dist = float("inf")
            #return the node with the closest distance to the turning point
            for turn in candidates:
                node_id = osmnx.nearest_nodes(
                    self.consolidated_graph, 
                    X=turn["poi"].x, Y=turn["poi"].y
                )
                node = self.consolidated_graph.nodes[node_id]
                #distance to nearest node
                dist_m = osmnx.distance.great_circle(
                    node["y"], node["x"], turn["poi"].y, turn["poi"].x
                )
                if dist_m < closest_dist and node.get("street_count", 0) > 2:
                    closest_dist = dist_m
                    intersection = node_id
            
            self.intersection = Intersection(
                node_id=intersection,
                original_graph=self.intersection_graph,
                consolidated_graph=self.consolidated_graph
            )
            self.observations["intersection_legs"] = self.intersection
            return self.intersection 

        #for a straight, take the intersection with the highest intensity
        line_coordinates = [
            (point["lon"], point["lat"])
            for point in self.geometry
            if point.get("lon") is not None and point.get("lat") is not None
        ]
        trajectory = shapely.geometry.LineString(line_coordinates)

        def get_candidate_node(buffer=25):
            highest_intensity = 0
            intersection = None
            buffer_g = self.transform(
                shapely.buffer(
                    self.transform(trajectory, 4326, 3857),
                    distance=buffer,
                ),
                3857,
                4326,
            )
            try:
                truncated_graph = osmnx.truncate.truncate_graph_polygon(
                    self.consolidated_graph, buffer_g, truncate_by_edge=True
                )
            except ValueError as e:
                return None
            for osmid, node in truncated_graph.nodes(data=True):
                #this sometimes ends with no intersections found
                node_point = shapely.geometry.Point(node["x"], node["y"])
                if node.get("street_count", 0) <= 2:
                    continue
                candidate = Intersection(
                    node_id=osmid,
                    original_graph=self.intersection_graph,
                    consolidated_graph=self.consolidated_graph
                )
                intensity = candidate.get_intensity(unfiltered=True)
                if intensity > highest_intensity:
                    highest_intensity = intensity
                    intersection = candidate
            return intersection

        #look through all nodes in a buffer of 20 meters. expand by 5 every time until an intersection is found or a max buffer of 30 meters is reached
        buffer = 20
        while buffer <= 300:
            intersection = get_candidate_node(buffer=buffer)
            if intersection is not None:
                break
            buffer += 5

        self.intersection = intersection
        return intersection

    def infer_turn_direction(self, window_size=7, angle_threshold=20, min_velocity=5, add_to_observations=True):
        
        #helper for outputting direction based on angle change
        def direction_from_angle_change(change): 
            match change:
                case change if change > angle_threshold:
                    direction = "right"
                case change if change < -angle_threshold:
                    direction = "left"
                case _:
                    direction = "straight"
            return direction
        #machines are such messy coders. TODO: clean this up, gain understanding, and keep avoiding it for tasks other than test fixtures and the like
        self.moving_window_heading_change(window_size=window_size)
        turn_events = self.detect_turns(
            angle_threshold=angle_threshold, min_velocity=min_velocity
        )
        #initial checks, not looking at consolidaed graph yet
        if not turn_events:
            direction = "straight"
            if add_to_observations:
                self.observations["turn_direction"] = direction
            return direction
        event_changes = [
            max(event, key=lambda point: abs(point["angle_change"]))["angle_change"]
            for event in turn_events
        ]
        if len(event_changes) > 1 and abs(sum(event_changes)) <= max(angle_threshold, 30):
            direction = "straight"
            if add_to_observations:
                self.observations["turn_direction"] = direction
            return direction

        if self.consolidated_graph is None or self.intersection_graph is None:
            turning_point = max(
                (point for event in turn_events for point in event),
                key=lambda point: abs(point["angle_change"]),
            )
            direction = direction_from_angle_change(turning_point["angle_change"])
            if add_to_observations:
                self.observations["turn_direction"] = direction
            return direction

        self.intersection_graph = osmnx.bearing.add_edge_bearings(
            self.intersection_graph
        )

        trajectory_matches = []
        for endpoint, points in (
            ("start", self.geometry[:3]),
            ("end", self.geometry[-3:]),
        ):
            bearing = self.average_bearing(points)
            if bearing is None:
                continue
            if endpoint == "start":
                bearing = self.to_signed_bearing(bearing + 180)
            trajectory_matches.append((endpoint, self.average_position(points), bearing))

        if len(trajectory_matches) != 2:
            if add_to_observations:
                self.observations["turn_direction"] = "straight"
            return "straight"

        geod = pyproj.Geod(ellps="WGS84")
        
        turn_match = self.get_turn_intersection(turn_events, window_size=window_size, angle_threshold=angle_threshold, min_velocity=min_velocity)
        turning_point = turn_match.get_node(consolidated=False) if turn_match else None
        #Check, which leg will match the trajectory start and end points best, based on angle and distance to the trajectory points
        turn_event_match = None #event match means a detecterd matching turn event
        if turn_match:
            candidates = {"start": [], "end": []} #candidates for legs matching start and end of trajectory
            legs = turn_match.get_legs()
            for leg in legs:
                leg_bearing = leg[2].get("bearing")
                leg_bearing = self.to_signed_bearing(float(leg_bearing))
                node = turn_match.get_node(consolidated=False)

                for endpoint, position, trajectory_bearing in trajectory_matches:
                    angle_difference = abs(self.to_signed_bearing(
                        leg_bearing - trajectory_bearing
                    ))
                    #if angle difference > 90, revert the leg bearing to the opposite direction and recalculate
                    if angle_difference > 90:
                        leg_bearing = self.to_signed_bearing(leg_bearing + 180)
                        angle_difference = abs(self.to_signed_bearing(
                            leg_bearing - trajectory_bearing
                        ))
                    _, _, distance = geod.inv(
                        position["lon"], position["lat"], node["x"], node["y"]
                    )
                    candidates[endpoint].append({
                        "angle_difference": angle_difference,
                        "distance_m": distance,
                        "leg_bearing": leg_bearing,
                    })

            #compare the leg-candidates bearing with trajectory
            if candidates["start"] or not candidates["end"]:
                best_start = min(
                    candidates["start"],
                    key=lambda match: (match["angle_difference"], match["distance_m"]),
                )
                best_end = min(
                    candidates["end"],
                    key=lambda match: (match["angle_difference"], match["distance_m"]),
                )
                incoming_bearing = self.to_signed_bearing(best_start["leg_bearing"] + 180)
                turn_angle = self.to_signed_bearing(best_end["leg_bearing"] - incoming_bearing)
                leg_separation = abs(self.to_signed_bearing(
                    best_end["leg_bearing"] - best_start["leg_bearing"]
                ))
                opposite_leg_deviation = abs(180 - leg_separation)
                direction = (
                    "straight" if opposite_leg_deviation <= angle_threshold
                    else "right" if turn_angle > 0
                    else "left"
                )
                alignment_error = max(
                    best_start["angle_difference"], best_end["angle_difference"]
                )
    
                turn_event_match = {
                    "alignment_error": alignment_error,
                    "direction": direction,
                    "turn_angle": turn_angle,
                    "turning_point": turn_match.get_node(consolidated=False),
                }
        
        if not turn_event_match:
            #get turning point closest to Intersection node
            direction = direction_from_angle_change(turning_point["angle_change"])
            if add_to_observations:
                self.observations["turn_direction"] = direction
            return direction
        
        #check alignment error and if it is too high: uncertain
        alignment_error, direction, turn_angle, turning_point = turn_event_match.values()
        if alignment_error > 60:
            if add_to_observations:
                self.uncertain = True
            direction = direction_from_angle_change(turning_point["angle_change"])
        if add_to_observations:
            self.observations["turn_direction"] = direction
        return direction

    def infer_intensity(self, window_size=7, angle_threshold=20, min_velocity=5, add_to_observations=True):
        if not self.consolidated_graph or not self.intersection_graph:
            raise Exception("Intersection graphs not set.")

        intersection = self.get_turn_intersection(
            self.detect_turns(
                angle_threshold=angle_threshold, min_velocity=min_velocity
            ),
            window_size=window_size, angle_threshold=angle_threshold, min_velocity=min_velocity
        )
        if intersection is None:
            if add_to_observations:
                self.observations["intensity"] = None
            return None

        if add_to_observations:
            self.observations["intensity"] = intersection.get_intensity()
        return intersection.get_intensity()

    def set_intersection_graphs(self, path_graph=None, path_consolidated=None, buffer=300, graph=None, consolidated=None):
        # get buffer around clip maneuver geometry
        traj = shape(self.geometry_geojson()["geometry"])
        buffer = self.transform(shapely.buffer(
                        self.transform(traj, 4326, 3857), distance=buffer), 
                    3857, 4326)

        #get consolidated intersections and cut to a buffer
        consolidated = consolidated or osmnx.io.load_graphml(filepath=path_consolidated)

        consolidated = osmnx.truncate.truncate_graph_polygon(
            consolidated, buffer, truncate_by_edge=True
            )
        self.consolidated_graph = consolidated
        
        #get intersection geometry from .osm file or argument
        graph = graph or osmnx.io.load_graphml(filepath = path_graph)
        graph = osmnx.truncate.truncate_graph_polygon(
            graph, buffer, truncate_by_edge=True
            )
        self.intersection_graph = graph

    def geometry_geojson(self, human_readable=False, geom_type:GeometryType=GeometryType.LineString):
        coordinates = []
        if self.geometry is None: 
            self.geometry = []
        geom = super().geometry_geojson(geom_type=geom_type)
        start = int(self.start.pos * 1000)/1000
        properties = {
            "name": f"{Path(self.start.path).stem}_at_{start:.3f}s",
            "duration": self.get_duration(),
            "bookmarks": {
                "start": self.start.to_dict(), "end":self.end.to_dict()
                },
            "observations": self.observations
        }
        if self.parent and len(self.parent.tracks) > 0:
            track = self.parent.get_track_for_clip(self)
            if track is not None:
                video_start = track.get_video_by_title(Path(self.start.path).stem)
                video_end = track.get_video_by_title(Path(self.end.path).stem)
                properties["start"] = self.video_infos(video_start, human_readable)
                properties["end"] = self.video_infos(video_end, human_readable)
                properties["day"] = str(self.get_date())
        geom["properties"].update(properties)
        if geom_type == GeometryType.Points:
            for i, point in enumerate(self.geometry):
                geom["features"][i]["properties"] = {
                    ['ele']:      point['ele'],
                    ['dist']:     point['dist'],
                    ['orient']:   point['orient'],
                    ['dur']:      point['dur'],
                    ['vel']:      point['vel']
                }
        return geom