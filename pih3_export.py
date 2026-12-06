import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import folder_paths
import torch
from comfy_api.latest import ComfyExtension, io, ui

class PiH3FastSaveMP4(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="PiH3FastSaveMP4",
            display_name="Save MP4 (Fast Export)",
            category="video",
            inputs=[
                io.Image.Input("images"),
                io.Audio.Input("audio", optional=True),
                io.Float.Input("fps", default=24, min=1, max=120),
                io.String.Input("filename_prefix", default="pih3-video"),
            ],
            is_output_node=True,
        )

    @classmethod
    def execute(cls, images, fps, filename_prefix, audio=None):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Fast Export requires ffmpeg")
        frame_count, height, width, _ = images.shape
        folder, stem, counter, subfolder, _ = folder_paths.get_save_image_path(
            filename_prefix, folder_paths.get_output_directory(), width, height
        )
        name = f"{stem}_{counter:05}_.mp4"
        destination = Path(folder) / name
        with tempfile.TemporaryDirectory(prefix=".fast-mp4-", dir=folder) as temp:
            root = Path(temp)
            audio_path = root / "audio.wav"
            if audio is not None:
                sample_rate = int(audio["sample_rate"])
                waveform = audio["waveform"][0, :, : round(frame_count * sample_rate / fps)]
                samples = waveform.detach().transpose(0, 1).float().cpu().contiguous().numpy()
                samples = (samples.clip(-1, 1) * 32767).astype("<i2")
                with wave.open(str(audio_path), "wb") as wav:
                    wav.setnchannels(waveform.shape[0])
                    wav.setsampwidth(2)
                    wav.setframerate(sample_rate)
                    wav.writeframes(samples.tobytes())

            output = root / "video.mp4"
            command = [
                ffmpeg, "-nostdin", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
                "-r", str(fps), "-i", "pipe:0",
                *(["-i", str(audio_path)] if audio is not None else []),
                "-filter_threads", "2", "-vf", "scale=out_color_matrix=bt709",
                "-c:v", "libx264", "-preset", "ultrafast", "-threads", "6",
                "-crf", "19", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                "-color_primaries", "bt709", "-color_trc", "iec61966-2-1",
                *(["-c:a", "aac", "-b:a", "192k"] if audio is not None else []),
                "-movflags", "+faststart", str(output),
            ]
            diagnostics = root / "ffmpeg.log"
            with diagnostics.open("wb") as log, subprocess.Popen(command, stdin=subprocess.PIPE, stderr=log) as encoder:
                try:
                    for batch in images.detach()[..., :3].split(16):
                        if batch.device.type == "cpu":
                            data = (batch.float().numpy().clip(0, 1) * 255).astype("uint8", order="C")
                        else:
                            data = batch.mul(255).clamp_(0, 255).to(torch.uint8).contiguous().cpu().numpy()
                        encoder.stdin.write(memoryview(data).cast("B"))
                except BrokenPipeError:
                    pass
                finally:
                    encoder.stdin.close()
                try:
                    if encoder.wait(timeout=30):
                        raise RuntimeError(diagnostics.read_text(errors="replace").strip())
                finally:
                    if encoder.poll() is None:
                        encoder.kill()
            os.replace(output, destination)
        preview = ui.PreviewVideo([ui.SavedResult(name, subfolder, io.FolderType.output)])
        return io.NodeOutput(ui=preview)

class FastExportExtension(ComfyExtension):
    async def get_node_list(self):
        return [PiH3FastSaveMP4]

async def comfy_entrypoint():
    return FastExportExtension()
