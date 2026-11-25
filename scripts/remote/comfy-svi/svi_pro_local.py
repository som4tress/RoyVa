"""WanImageToVideoSVIProLocal: a one-file copy of the logic of KJNodes' WanImageToVideoSVIPro (Stable Video Infinity 2.0 PRO), so no custom-node pack has to be installed on the shared box.
Conditioning = [anchor latent (the ORIGINAL picture) | last N latent frames of the previous clip | zeros]; the mask is 0 only on the first latent frame. The output latent is an empty latent for the sampler.
Legacy node API (works on any ComfyUI version). Uses only comfy core. Changes no existing behaviour: it only adds a node."""
import torch
import comfy.latent_formats
import node_helpers
from comfy import model_management


class WanImageToVideoSVIProLocal:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"positive": ("CONDITIONING",), "negative": ("CONDITIONING",), "length": ("INT", {"default": 81, "min": 1, "max": 16384, "step": 4}),
                             "anchor_samples": ("LATENT",), "motion_latent_count": ("INT", {"default": 1, "min": 0, "max": 128, "step": 1})},
                "optional": {"prev_samples": ("LATENT",)}}
    RETURN_TYPES = ("CONDITIONING", "CONDITIONING", "LATENT")
    RETURN_NAMES = ("positive", "negative", "latent")
    FUNCTION = "run"
    CATEGORY = "conditioning/video_models"

    def run(self, positive, negative, length, anchor_samples, motion_latent_count, prev_samples=None):
        anchor = anchor_samples["samples"].clone(); B, C, T, H, W = anchor.shape
        total = (length - 1) // 4 + 1
        empty = torch.zeros([B, 16, total, H, W], device=model_management.intermediate_device())
        if prev_samples is None or motion_latent_count == 0:
            pad = total - anchor.shape[2]; cond = anchor
        else:
            motion = prev_samples["samples"][:, :, -motion_latent_count:].clone(); pad = total - anchor.shape[2] - motion.shape[2]; cond = torch.cat([anchor, motion], dim=2)
        if pad < 0: raise ValueError(f"SVI: anchor + motion latent frames exceed the clip's {total} latent frames")
        padding = comfy.latent_formats.Wan21().process_out(torch.zeros(1, C, pad, H, W, dtype=anchor.dtype, device=anchor.device))
        cond = torch.cat([cond, padding], dim=2)
        mask = torch.ones((1, 1, total, H, W), device=anchor.device, dtype=anchor.dtype); mask[:, :, :1] = 0.0
        positive = node_helpers.conditioning_set_values(positive, {"concat_latent_image": cond, "concat_mask": mask})
        negative = node_helpers.conditioning_set_values(negative, {"concat_latent_image": cond, "concat_mask": mask})
        return (positive, negative, {"samples": empty})


NODE_CLASS_MAPPINGS = {"WanImageToVideoSVIProLocal": WanImageToVideoSVIProLocal}
NODE_DISPLAY_NAME_MAPPINGS = {"WanImageToVideoSVIProLocal": "WanImageToVideoSVIPro (local copy)"}
