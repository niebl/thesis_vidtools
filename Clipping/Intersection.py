if __package__:
    from .Serializable import Serializable, SerializableCollection
else:
    from Serializable import Serializable, SerializableCollection
import osmnx
import math
from pathlib import Path

class Intersection(Serializable):
    DEFAULT_WORKDIR = Path.home() / "Videos/clips"
    def __init__(self, node_id, original_graph=None, consolidated_graph=None, node=None, edges=None, 
            workdir=DEFAULT_WORKDIR, parent=None, oid=None
            ):
        #print(node_id, original_graph, consolidated_graph, node, edges)
        super().__init__(workdir=workdir, parent=parent, oid=oid)
        if((not original_graph or not consolidated_graph) and (not node or not edges)):
            raise Exception("missing arguments for initialization")
        self.node_id = node_id
        self.cons_g = consolidated_graph
        self.orig_g = original_graph
        self.node = node or self.get_node(init=True)
        self.legs = edges or self.get_legs(init=True)

        if original_graph is not None:
            self.orig_g = osmnx.bearing.add_edge_bearings(self.orig_g)

    @classmethod
    def from_dict(cls, data):
        return cls._from_dict(data)

    def to_dict(self):
        data = self._to_dict(exclude_keys=[
            "parent",
            "workdir",
            "verbose",
            "orig_g",
            "cons_g",
        ])
        return data

    def get_osm_coords_link(self):
        lat = self.node.get("y")
        lon = self.node.get("x")
        if lat is None or lon is None:
            raise Exception(f"Missing coordinates for node {self.node_id}")
        return f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=19/{lat}/{lon}"

    def get_intensity(self, unfiltered=False):
        #INTENSITY OF 1-3
        INTENSITY_BY_HIGHWAY = {
            "residential": 1,
            "living_street": 1,
            "service": 1,
            "unclassified": 1,
            "secondary": 2,
            "tertiary": 2,
            "trunk": 3,
            "primary": 3,
            "motorway": 3,
        }
        INTENSITY_UNFILTERED = {
            "residential": 1,
            "living_street": 1,
            "service": 1,
            "unclassified": 2,
            "secondary": 3,
            "tertiary": 4,
            "trunk": 5,
            "primary": 6,
            "motorway": 7,
        }
        highway_types = set()
        for orig_id, other, data in self.get_legs():
            highway = data.get("highway")
            if highway is None:
                continue
            highway_types.add(str(highway))
        
        intensity = max(
            (
                INTENSITY_BY_HIGHWAY[highway]
                for highway in highway_types
                if highway in INTENSITY_BY_HIGHWAY
            ),
            default=None,
        )
        return intensity
    
    def leg_count(self):
        exclude = ["path", "cycleway", "footway", "steps", "track"]
        
        leg_count = 0
        for leg in self.get_legs():
            if not leg[2].get("highway") in exclude:
                if leg[2].get("oneway", False) is True:
                    leg_count += 0.5
                else:
                    leg_count += 1
        return leg_count
        #return math.ceil(leg_count)

    def get_osmid_originals(self):
        node = self.cons_g.nodes.get(self.node_id, {})
        original_ids = node.get("osmid_original", [])
        return original_ids

    def get_node(self, consolidated=False, init=False):
        if not init and self.node is not None:
            return self.node

        if self.node_id is not None:
            graph = self.cons_g if consolidated else self.orig_g
            node_id = self.node_id

            if not consolidated:
                node = self.cons_g.nodes.get(node_id, {})
                original_ids = node.get("osmid_original", [])
                if not isinstance(original_ids, list):
                    original_ids = [original_ids]

                if original_ids:
                    node_id = int(original_ids[0])
                    if node_id not in graph:
                        raise KeyError(
                            f"Original node {node_id} is missing from the original graph."
                        )

            return graph.nodes[node_id]

    def get_legs(self, init=False):
        if not init and self.legs is not None:
            return self.legs
        orig_ids = self.cons_g.nodes[self.node_id].get("osmid_original", [])
        if not isinstance(orig_ids, list):
            orig_ids = [orig_ids]
        orig_ids = [int(orig_id) for orig_id in orig_ids]
        orig_set = set(orig_ids)

        legs = []
        exclude = ["path", "cycleway", "footway", "steps", "track"]
        for orig_id in orig_ids:
            if orig_id not in self.orig_g:
                print(f"    Original node {orig_id} not found in intersection graph.")
                continue
            for u, v, key, data in self.orig_g.edges(orig_id, keys=True, data=True):
                other = v if u == orig_id else u
                if other in orig_set or data.get("highway") in exclude:
                    continue
                legs.append((orig_id, other, data))
        return legs