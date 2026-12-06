"""A CPU-only build gate: test the built runtime and the exact node graph."""
import json, pathlib, sys
root=pathlib.Path("/opt/comfyui-baked")
sys.path.insert(0,str(root))
sys.argv=[sys.argv[0],"--cpu","--offline","--disable-all-custom-nodes","--whitelist-custom-nodes","piflow","pih3_export"]
import main
import nodes
import runpod, torch, av, aiohttp, PIL, imageio_ffmpeg
assert torch.version.cuda=="13.0", torch.version.cuda
assert pathlib.Path(imageio_ffmpeg.get_ffmpeg_exe()).is_file()
loop, _, _=main.start_comfyui()
loop.close()
graph=json.loads(pathlib.Path(__file__).with_name("workflow.json").read_text())
missing={n["class_type"] for n in graph.values()}-nodes.NODE_CLASS_MAPPINGS.keys()
if missing:
    raise SystemExit("Missing graph nodes: "+", ".join(sorted(missing)))
print("Exact Pi-H3 graph node registry passed (CPU image check)")
