import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import aiohttp
import runpod

VOLUME=Path("/runpod-volume")
COMFY=Path(os.environ.get("COMFYUI_DIR", "/opt/comfyui-baked"))
GRAPH=json.loads(Path(__file__).with_name("workflow.json").read_text())
NODE_NAMES={key:node["class_type"] for key,node in GRAPH.items()}

def create_comfy_directory(root):
    import imageio_ffmpeg
    from PIL import Image, ImageDraw
    for name in ("input","output","bin","custom_nodes"):
        (root/name).mkdir()
    (root/"bin/ffmpeg").symlink_to(imageio_ffmpeg.get_ffmpeg_exe())
    for name in ("piflow","pih3_export"):
        (root/"custom_nodes"/name).symlink_to(COMFY/"custom_nodes"/name,target_is_directory=True)
    config=root/"models.yaml"
    config.write_text("pih3:\n  base_path: /runpod-volume/models\n"
                      "  diffusion_models: diffusion_models\n  text_encoders: text_encoders\n"
                      "  vae: vae\n  loras: loras\n")
    image=Image.new("RGB",(768,768),"#142337")
    draw=ImageDraw.Draw(image)
    draw.rounded_rectangle((120,200,650,620),radius=35,fill="#224d55")
    draw.ellipse((250,225,510,485),fill="#fed182")
    draw.rectangle((0,558,767,624),fill="#417783")
    image.save(root/"input/reference.png")
    return config

def verify(path):
    import av
    with av.open(str(path)) as mp4:
        video=next(s for s in mp4.streams if s.type=="video")
        audio=next(s for s in mp4.streams if s.type=="audio")
        result={"width":video.width,"height":video.height,"frames":video.frames,
                "videoCodec":video.codec_context.name,"audioCodec":audio.codec_context.name,
                "seconds":float(video.duration*video.time_base),"bytes":path.stat().st_size}
    if (result["width"],result["height"],result["frames"],result["audioCodec"])!=(768,768,120,"aac"):
        raise ValueError(result)
    with path.open("rb") as stream:
        result["sha256"]=hashlib.file_digest(stream,"sha256").hexdigest()
    return result

async def render(root,p,started):
    async with aiohttp.ClientSession(base_url="http://127.0.0.1:8188",timeout=aiohttp.ClientTimeout(total=165)) as session:
        while True:
            if p.poll() is not None:
                raise RuntimeError("Comfy child exited " + str(p.returncode))
            try:
                async with session.get("/system_stats",timeout=1) as reply:
                    reply.raise_for_status()
                    stats=await reply.json()
                    gpu=stats["devices"][0]["name"]
                    if "RTX 5090" not in gpu:
                        raise RuntimeError("Mismatched GPU " + gpu)
                    break
            except (aiohttp.ClientError,asyncio.TimeoutError):
                await asyncio.sleep(0.2)
        ready=time.monotonic()
        print("COMFY_HTTP_READY",round(ready-started,3),gpu,flush=True)
        graph_id=str(uuid.uuid4())
        execution_started=None
        node_events=[]
        filename=None
        progress=[]
        async with session.ws_connect("/ws",params={"clientId":graph_id},heartbeat=15) as events:
            async with session.post("/prompt",json={"client_id":graph_id,"prompt_id":graph_id,"prompt":GRAPH}) as reply:
                if reply.status!=200:
                    raise RuntimeError(f"Workflow rejected {await reply.text()}")
            async for message in events:
                if message.type!=aiohttp.WSMsgType.TEXT:
                    continue
                event=json.loads(message.data)
                kind,event_data=event["type"],event["data"]
                if event_data.get("prompt_id")!=graph_id:
                    continue
                now=time.monotonic()
                at=round(now-started,3)
                if kind=="execution_start":
                    execution_started=now
                elif kind=="executing":
                    key=event_data.get("node")
                    if key is not None:
                        item=(key,NODE_NAMES.get(key),at)
                        node_events.append(item)
                        print("COMFY_NODE",*item,flush=True)
                elif kind=="progress" and len(progress)<30:
                    progress.append((event_data.get("node"),event_data.get("value"),at))
                    print("COMFY_PROGRESS",*progress[-1],flush=True)
                elif kind in {"execution_error","execution_interrupted"}:
                    raise RuntimeError(json.dumps({k:event_data.get(k) for k in ("node_id","exception_type","exception_message")}))
                elif kind=="executed" and event_data.get("node")=="15":
                    name=event_data["output"]["images"][0]["filename"]
                    if Path(name).name!=name or not name.endswith(".mp4"):
                        raise ValueError("Unexpected output name")
                    filename=name
                elif kind=="execution_success":
                    if not filename or execution_started is None:
                        raise RuntimeError("Missing output or execution timestamp")
                    return root/"output"/filename,{"gpu":gpu,"comfyReadySeconds":round(ready-started,3),
                        "workflowSeconds":round(now-execution_started,3),"nodes":node_events,"progress":progress}
    raise RuntimeError("WebSocket closed")

def require_model_volume():
    if not os.path.ismount(VOLUME):
        raise RuntimeError("Expected the weights-only Network Volume")
    manifest=json.loads(Path(__file__).with_name("models-manifest.json").read_text())
    for model in manifest:
        p=VOLUME/"models"/model["target"]
        if not p.is_file() or p.stat().st_size!=model["bytes"]:
            raise RuntimeError(f"Missing or wrong-sized model: {model['target']}")

async def handler(_job):
    started=time.monotonic()
    require_model_volume()

    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        config=create_comfy_directory(root)
        env=dict(os.environ,PATH=str(root/"bin")+os.pathsep+os.environ["PATH"],HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
        print("COMFY_CHILD_START",flush=True)
        p=subprocess.Popen([sys.executable,"-u",str(COMFY/"main.py"),"--disable-dynamic-vram",
            "--listen","127.0.0.1","--port","8188","--base-directory",str(root),"--extra-model-paths-config",
            str(config),"--disable-all-custom-nodes","--whitelist-custom-nodes","piflow","pih3_export","--offline",
            "--disable-metadata"],cwd=COMFY,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors="replace",bufsize=1)
        def monitor_comfy_output():
            for raw in p.stdout:
                line=raw.rstrip()
                text=line.lower()
                if any(word in text for word in ("load","offload","cuda","vram","error","traceback","t/s","prompt executed","it/s")):
                    print("COMFY_TRACE",round(time.monotonic()-started,3),line,flush=True)
                else:
                    print(line,flush=True)

        pump=threading.Thread(target=monitor_comfy_output,daemon=True)
        pump.start()

        try:
            src,result=await asyncio.wait_for(render(root,p,started),timeout=165)
            target=root/"verified.mp4"
            subprocess.run([str(root/"bin/ffmpeg"),"-nostdin","-v","error","-i",str(src),"-map","0:v:0",
                "-map","0:a:0","-t","5","-c:v","copy","-c:a","aac","-movflags","+faststart",str(target)],
                check=True,timeout=12)
            result.update(output=verify(target),handlerSeconds=round(time.monotonic()-started,3))
            print("COMFY_OUTPUT_VERIFIED",result["output"],flush=True)
            if target.stat().st_size > 6 * 1024 * 1024:
                raise RuntimeError("Verified MP4 exceeds safe inline output size")
            result["mp4Base64"]=base64.b64encode(target.read_bytes()).decode("ascii")
            return result
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            pump.join(timeout=1)
if __name__ == "__main__":
    runpod.serverless.start({"handler":handler})
