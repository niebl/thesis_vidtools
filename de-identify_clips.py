from Clipping import Clips
from pathlib import Path
import time
import math
from tqdm import tqdm

def main():
    WORKDIR = Path.home() / "Projects/Bike Footage/"
    INPUT_MAPDATA = WORKDIR / "mapdata" / "zurich_highways.osm"
    GRAPHML_LOCATION = WORKDIR / "mapdata" / "zurich_graph.graphml"
    GRAPHML_LOC_CONSOLIDATED = WORKDIR / "mapdata"
    TOLERANCE = 15

    start = time.time()
    verbose = True    
    def log(*args, end="\n", verbose=verbose):
        current = time.time()
        runtime = math.floor( (current - start) * 1000 )
        runtime = str(f"{runtime:,d}").rjust(13," ") + "ms"

        if verbose: print(runtime, *args, end=end)

    log("- loading clip data...")

    clips = WORKDIR / "clips_zurich/clips.json"
        
    clips = Clips.from_file(clips, verbose=True)
    log("- relinking clip data...")
    clips.build_parent_tree()
    try:
        clips.relink(verbose=True)
    except Exception as e:
        print(f"Error relinking clips. tracks and videos will not be usable: {e}")
        clips.tracks = []

    #clips.clips = clips.clips[:15]

    #run detections on all clips
    log(f"- running detections")
    for clip in tqdm(clips.clips):
        log(f"- running detections on clip {clip.clip_name()}...")
        clip.run_detections(verbose=False)
        clips.save_clip_data(WORKDIR / "clips_zurich/clips.json")

if __name__ == "__main__":
    import onnxruntime as ort
    from onnxruntime import InferenceSession
    
    # Save the original __init__
    _original_init = InferenceSession.__init__
    
    def _patched_init(self, path_or_bytes, sess_options=None, providers=None, **kwargs):
        if providers is None:
            # Force CUDA as the first provider, CPU as fallback
            providers = ['CUDAExecutionProvider', 'CPUExecutionProvider']
        _original_init(self, path_or_bytes, sess_options, providers, **kwargs)
    
    # Apply the patch
    InferenceSession.__init__ = _patched_init

    main()