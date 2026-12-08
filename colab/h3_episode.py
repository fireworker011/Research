"""One-click MiniMax H3 episode trailers (game-style homage, original story).

`episode.json` is the only input. Every beat is one 10-second H3 clip
(I2V from a clean still, last-frame chain, or T2V), or a `ui` beat (a frozen
frame with a pause menu, no GPU). A beat may show only a `trim` window of its
clip, and may `reuse` a take from a sibling episode's raw/. Raw clips get a
HUD (or subtitles only in cutscenes), title / mission-failed / end cards, and
an audio crossfade stitch. Output lands in `episodes/<slug>/final/`.

What the first render taught (measured against the reference video):
- every prop was injected into every prompt → the firewood truck appeared in
  the noren shot, the bicycle shot and inside the barbershop. Props are now
  per beat and every prompt carries a one-location continuous-take lock.
- 10s shots vs the reference's ~4s cuts → `trim`, and short `ui` freezes.
- the joke is "ordinary footage, crime-game HUD" → `tone: mundane` rejects
  set-piece words; endings are `cards.fail` (ミッション失敗), not Complete.

Isolation from the production Grokbot pipeline:
- own Drive root `minimax-h3-comfyui/episodes/<slug>/` (inbox/queued/output of
  the Coconala I2V bot are never touched; only `models/` is shared read-only)
- own prompt builder + validator (the Coconala ad validator is not used)
- Imagine 2.0 is never called (no XAI key, no hoodie-woman default prompt)
- no Automation; one explicit run renders every beat in one runtime, then stops
- HUD is composited after rendering, never burned into a first frame

Prompts are English; only speech inside 「」 is Japanese. Affiliate strings,
minors, brand IP, the referenced video's story elements, and audio meta
phrases that H3 reads aloud are rejected before any GPU time is spent.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from google.colab import userdata as _COLAB_USERDATA
except ImportError:
    _COLAB_USERDATA = None

try:
    import torch
except ImportError:
    torch = None  # type: ignore[assignment]

from PIL import Image

from h3_hud import (
    HudError,
    card_clip,
    compose_beat,
    expected_stitch_duration,
    extract_frame,
    find_font,
    probe_duration,
    probe_video_size,
    render_complete_layer,
    render_end_card,
    render_fail_card,
    render_hud_layer,
    render_menu_layer,
    render_mission_layer,
    render_subtitle_layer,
    render_title_card,
    still_clip,
    stitch,
    synthetic_clip,
)
from h3_i2v_phone import (
    BRANCH,
    REPO,
    TURBO_LORA_NAME,
    collect_output_videos,
    github_raw,
    i2v_download_jobs,
    newest_mp4,
    stage_image_into_input,
)
from h3_i2v_runtime import (
    COMFY_DIR_DEFAULT,
    PORT,
    STOCK_FL2VA_UNET,
    comfy_free,
    comfy_up,
    detect_vram_gb,
    ensure_comfy,
    fetch_weight,
    is_erotic_unet_name,
    pick_stock_fl2va,
    post_prompt,
    start_comfy,
    stop_comfy,
    wait_prompt,
)
from h3_motion_graphics import (
    FORBIDDEN_IN_PROMPT,
    I2VA_HEADER,
    STUDIO_I2V_MINOR_RE,
    STUDIO_SAFETY_CLAUSE_RE,
    assert_i2va_graph,
    build_i2va_graph,
)
from h3_r2v_core import is_oom_error
from h3_episode_packs import (
    CAMERA_PACKS,
    COMBAT_MODES,
    CONNECT_MODES,
    DEFAULT_CAMERA_PACK,
    DEFAULT_CONNECT,
    END_CONNECT_MODES,
    FIGHT_STORIES,
    DOG_MODES,
    DOG_OVERLAY_KEYS,
    GIN_MODES,
    GIN_OVERLAY_KEYS,
    SPECIES_MODES,
    SPECIES_OVERLAY_KEYS,
    HOSPITAL_ENCOUNTERS,
    INVITE_POSE_MODES,
    INVITE_POSE_OVERLAY_KEYS,
    PRESET_CANON,
    PRESET_ALIASES,
    STORY_MODES,
    STORY_OVERLAY_KEYS,
    TOILET_MODES,
    TOILET_OVERLAY_KEYS,
    TSUNO_MODES,
    TSUNO_OVERLAY_KEYS,
    canonical_camera,
    canonical_camera_distance,
    canonical_dirt,
    canonical_enemy_kind,
    canonical_look,
    canonical_place,
    canonical_time,
    canonical_weather,
    canonical_dog,
    AYA_SWEAT_PHRASES,
    CAMERA_DISTANCE_MODES,
    DIRT_MODES,
    ENEMY_KIND_MODES,
    LOOK_MODES,
    PLACE_MODES,
    TIME_MODES,
    WEATHER_MODES,
    build_limbs_for,
    dirt_phrase_for,
    resolve_aya_part,
    canonical_combat,
    canonical_closeup,
    canonical_messyblow,
    canonical_missionlg,
    canonical_connect,
    canonical_end_connect,
    canonical_gin,
    canonical_invite_pose,
    canonical_preset,
    canonical_ride_person,
    canonical_species,
    canonical_story,
    REI_ATTACK_MODES,
    REI_ATTACK_OVERLAY_KEYS,
    REI_BEAST_MODES,
    REI_BEAST_OVERLAY_KEYS,
    REI_ESCAPE_OVERLAY_KEYS,
    REI_FILTH_BODY,
    REI_FILTH_HINT,
    REI_FILTH_SEAT,
    REI_KISS_MODES,
    REI_KISS_OVERLAY_KEYS,
    REI_MAST_MODES,
    REI_MAST_OVERLAY_KEYS,
    REI_MOTH_MODES,
    REI_MOTH_OVERLAY_KEYS,
    REI_ORAL_MODES,
    REI_ORAL_OVERLAY_KEYS,
    REI_POSE_MODES,
    REI_POSE_OVERLAY_KEYS,
    REI_TOILET_MODES,
    REI_TOILET_OVERLAY_KEYS,
    canonical_checkpoint,
    canonical_toilet,
    canonical_tsuno,
    canonical_rei_attack,
    canonical_rei_beast,
    canonical_rei_kiss,
    canonical_rei_mast,
    canonical_rei_moth,
    canonical_rei_oral,
    canonical_rei_pose,
    canonical_rei_toilet,
    describe_run,
    expand_presets,
    parse_appear,
    parse_scenes,
    scenes_to_choices,
)
from h3_t2v import assert_t2v_graph, build_t2v_graph

SCHEMA = "h3-episode/v1"
DRIVE_ROOT_DEFAULT = "/content/drive/MyDrive/minimax-h3-comfyui"
EPISODES_DIRNAME = "episodes"
REPO_EPISODES_DIR = "minimaxh3/episodes"
# H3 canvases are multiples of 32. 1280x720 is not valid; stills are scaled here.
CANVAS: dict[str, tuple[int, int]] = {"16:9": (1024, 576), "9:16": (576, 1024)}
OUTPUT_SIZE: dict[str, dict[int, tuple[int, int]]] = {
    "16:9": {720: (1280, 720), 1080: (1920, 1080)},
    "9:16": {720: (720, 1280), 1080: (1080, 1920)},
}
# GPU length tries the beat's clip first, then these shorter fallbacks (OOM).
DURATION_LADDER = (10.0, 8.0, 6.0)
# Ward options stack: toilet, gin, tsuno, dog, species, then Rei. Cap covers the fullest stack.
MAX_BEATS = 80
# ui = a frozen frame of the previous beat with a pause-menu drawn on it (no GPU, no prompt)
SOURCES = ("still", "chain", "t2v", "ui")
STILL_AS = ("first", "last", "both")
# Last-frame lock: Picture 2 is the end of the clip, not a 10.00s timestamp (OOM may shorten 10→8→6).
STILL_LAST_HEADER = (
    "How the reference pictures align with the target video — "
    "Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
    "Picture 2 (from Shot 10) aligns with the last frame of the target video."
)
# mundane = the reference's comedy: the footage stays ordinary, only the HUD text is a crime game.
# action = the old default (game physics allowed). tone is opt-in so existing episodes keep validating.
TONES = ("mundane", "action")
EPISODE_DIRS = ("stills", "input", "output", "raw", "hud", "hud/png", "final", "logs")
CARD_TITLE_S = 2.6
CARD_END_S = 3.2
CARD_SECONDS = (1.5, 6.0)
FAIL_TEXT_DEFAULT = "ミッション失敗"
# A beat may show only a window of its GPU clip (the reference cuts every ~4s; H3 drifts after ~5s).
# Meeting beats that start at 0.00 and trim to 4–10s render that GPU length (not a discarded 10s tail).
MIN_TRIM_S = 1.5
UI_SECONDS = (1.5, 5.0)
ORIGINAL_LINE = "舞台・人物・物語はオリジナル"
# Files a fresh Colab runtime needs in /content. Fetched from GitHub, cached in Drive episodes/_lib/.
EPISODE_HELPERS = (
    "colab/h3_r2v_core.py",
    "colab/h3_motion_graphics.py",
    "colab/h3_t2v.py",
    "colab/h3_i2v_phone.py",
    "colab/h3_i2v_job.py",
    "colab/h3_i2v_runtime.py",
    "colab/h3_hud.py",
    "colab/h3_episode.py",
    "colab/h3_episode_packs.py",
    "colab/h3_episode_colab_main.py",
)

LORA_FILES = {
    "turbo4": TURBO_LORA_NAME,
    "turbo8": "minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors",
    "larry": "minimax_h3_turbo_v4_step600_ema_comfy.safetensors",
    "cinema": "Minimax_H3_cinematic_DY.safetensors",
    "combat": "H3_Combat_V2.safetensors",
    "mystic": "MysticXXX_MMH3-V4.safetensors",
    # Story-pack oral act (h3-lora-studio catalog blowjob-h3).
    "blowjob": "MM-H3_Blowjob_v3.safetensors",
    # H3 futanari growth (Mistermango23 v5.1). Trained words: penis growth.
    "futatf": "MiniMax-H3_Futa_Transformations_LoRA_V5.1.safetensors",
    # H3 seated masturbation / orgasmic contractions.
    "mast": "H3_masturbate_orgasm_v1.4.safetensors",
    # H3 facial. Strength 1.0; lower falls back to a paint-bucket shot. Trigger CUMSH0T.
    "cumshot": "epic_cumshots-MiniMaxH3-ALPHA-CUMSH0T.safetensors",
    # Cxy kiss v0.2 beta. Primary video file is step1200. No trigger word. Strength stays 0.5.
    # The image LoRA and step1000 are other files. Author: tongue motion is still limited.
    "kiss": "cxy_kiss_lora_h3_v02_step1200.safetensors",
    # az420 Side Riding Cowgirl MiniMaxH3 2. Side-view riding insertion. Do not stack with AIO.
    "sideride": "cowgirl-side-2-mh3-e50-az420.safetensors",
    # H3 penis helper. Trigger PENISLORA. Creampie stacks use 0.45.
    "penis": "PLORA_H3_V2-step00006300.safetensors",
    # H3 pussy detail. No trigger. Creampie stacks use 0.4.
    "synth": "SynthPussy_H3_closeups_v1-step00008300.safetensors",
    # Final Thrust V1. Vaginal internal finish only. 0.55 stays photoreal; higher goes 3D.
    "thrust": "H3_FinalThrust.safetensors",
    # Oral creampie only. Trigger CUMOUF. Not for vaginal, anal, or facial beats.
    "cumouf": "CUMOUF_oral_creampie_H3_v1.safetensors",
    # az420 cunnilingus. Trigger performing cunnilingus.
    "cunny": "cunny-mh3-e62-az420.safetensors",
    # Thumb in anus. Civitai 2904444 fileId 3168734. Trigger thum1n8utt stays on the beat.
    # Strength 0.55. The page URL is not the weight.
    "thumbinbutt": "MiniMax H3 - ThumbInButt.safetensors",
    # Quadruped helper. Page only; no file id invented. The page URL is not fetched.
    "furryenh": "furry-enhancer-video.safetensors",
    # Spread helper. Filename from the ward spec. No download id.
    "spread": "minimax_h3_pussy_spread_v0.2.safetensors",
    "slime": "slime_girls-MMH3-v1.0.safetensors",
    # Biped anthro only. Page only; do not stack this on the quadruped dog.
    "anthro": "eleptors-furry-anthro-lora-minimax-h3.safetensors",
    # Photoreal seasoning when the anthro reads as a drawing. No page was given, so it is not fetched.
    "amateur": "amateur-photoreal-h3.safetensors",
    # 3D tentacle pack only. 2D-General (version 3293041) is not registered.
    "tentacles3d": "Tentacles-3D_minimaxh3_3344593_epoch_7.safetensors",
    # Tentacles H3 1.0.1. No trained word. Sample stacks use 0.9 with mystic, 0.95 alone.
    # Model 2971784 version 3367732 fileId 3255755. The vine fill stays on tentacles3d.
    "tentacles101": "Tentacles_H3_101_.safetensors",
    # Facial ropes. Trigger cmst stays on the beat, not in the action.
    "cmst": "face_cum_000001000.safetensors",
    # Jack-O pose. No trigger word. Wash push and the horn bedroom anal. Not stacked with doggy.
    "jacko": "jackoPoseMinimaxH3V1_v1.safetensors",
    # Spooning Sex - Leg Up. Trained sentence stays on the beat trigger, not in the action.
    # Model 1803312 version 3444113 fileId 3342746. Cuddle Cup is no longer fetched.
    "spoonlg": "spooning-sex-mh3-e34-az420.safetensors",
    # Cylindrical onahole on an upright shaft. No trained word. Gin-only row.
    # Model 3020417 version 3429399 fileId 3324978.
    "alizevert": "alizevert20.safetensors",
    # Old audio-only moan file. Still registered. apply_cast_voices does not stack it.
    # Trigger jpnMoans stays off the action. The erotic slot is aerith.
    "jpnmoans": "minimax-jav-voice.safetensors",
    # Japanese speech, audio only. No trained word. The name stays out of the prompt.
    # Model 3062191 version 3485380 fileId 3393205. Page sets no strength.
    "aerith": "minimax-FF7aerith-voice-jp.safetensors",
    # Enemy women. Audio only. Lines stay kana. The name stays out of the prompt.
    # Model 3040101 version 3485342 fileId 3393141. Page sets no strength.
    "yuffie": "minimax-FF7yuffie-voice-en-v2.safetensors",
    # Registered only. Do not add this key to a current beat extra, the dog overlays, or Jack-O push.
    # Trigger "Doggy style" stays off the action.
    "doggy": "MM-H3 - Doggy Style v1.safetensors",
    # Side/rear view so the shaft stays readable where it meets the pussy.
    # Civitai 2967815 version 3362792 fileId 3250615. No trigger word.
    "siderear": "MMH3_NSFW_Doggystyle_Sex_3354622_epoch_20.safetensors",
    # HMPussy V2. One file. Trained words Pussy, vagina, anus. Ward photoreal stays 0.40.
    # Model 2846342 version 3436891 fileId 3334021. The Eros file does not count.
    "anuspussy": "HMPussyV2.safetensors",
    # Renderoverse missionary I2V. Trigger missionary_renderoverse. Page strength 0.6.
    # Sample is steps 10, sampler er_sde, static lateral, already inside, no withdrawal.
    # Model 3071886 version 3499342 fileId 3411436.
    "missionlg": "minimax-h3-missionary-renderoverse-i2v-r16-v1.safetensors",
    # Messy oral. Trigger ME$$Y. Sample strength 1.0. Face-fuck, spit foam, pull-out.
    # Ward oral stays on blowjob v3. Registered only.
    # Model 2997232 version 3399472 fileId 3289886.
    "messyblow": "MessyBlowjob_v1_H3.safetensors",
    # Extreme close-up of a join. Sample strength 0.5. No trained word.
    # A ward frame keeps both feet, so this key stays off the beats.
    # Model 2997416 version 3399711 fileId 3290118.
    "closeup": "closeup_nsfw.safetensors",
    # FunPhantom facial. Version 3290895 fileId 3175377. Trigger cmst.
    # Drive copy uses this name. The version's published name is face_cum_000001000.safetensors.
    "cumfacial": "cum_facial_000005400.safetensors",
    # az420 dildo. Version 3282820 fileId 3167066. Trigger stays off the action.
    "solodildo": "dildoing-mh3-e60-az420.safetensors",
    # Self Anal Finger (Civitai 2988249). Card workflow: 1.0, prompt opens with anal_finger.
    # Version 3388162 fileId 3277184. Western toilet row only. Not ThumbInButt.
    "analfinger": "af_h3_vids512_imgs1024_000011750.safetensors",
    # Self Anal Fisting (Civitai 3016789). Trigger 4n4lfi5tin6. Version 3424713 fileId 3328774.
    # Published samples of this file use 0.9. Western toilet row only. Not the finger row.
    "analfist": "h3-selfanalfisting-k3nk-step00015400.safetensors",
    # Anal MiniMax. Sample prompt is Anal. No trained sentence. Version 3443995 fileId 3342621.
    # Model 3031553. The full-nelson pose stays in the action. The old hash file does not count.
    "fullnelson": "analMinimax_v1.safetensors",
    # Ref2VA UNet only. Registered only. No trigger. Do not add this key to a ward beat extra.
    "charswap": "h3_character_swap_pro4500_1000.safetensors",
    # Ref2VA UNet only. Registered only. Trigger LumiReal merges when this key is in extra.
    # Do not add this key to a ward beat extra. The long boilerplate stays on the job.
    "anime2real": "Anime2Realsim__H3.safetensors",
}
LORA_URLS = {
    "combat": "https://huggingface.co/JOKER141/MiniMax-H3-Combat-Base-V2/resolve/main/H3_Combat_V2.safetensors",
    "mystic": "https://huggingface.co/lynaNSFW/mysticxxx_MM_H3/resolve/main/MysticXXX_MMH3-V4.safetensors",
    "blowjob": "https://civitai.com/api/download/models/3285598?fileId=3169863",
    "futatf": "https://civitai.com/api/download/models/3212000?fileId=3093723",
    "mast": "https://civitai.com/api/download/models/3311155?fileId=3196458",
    "cumshot": "https://civitai.com/api/download/models/3202064?fileId=3083352",
    "kiss": "https://civitai.com/api/download/models/3410507?fileId=3302584",
    "sideride": "https://civitai.com/api/download/models/3327446?fileId=3213328",
    "penis": "https://civitai.com/api/download/models/3277703?fileId=3161784",
    "synth": "https://civitai.com/api/download/models/3204862?fileId=3086301",
    "thrust": "https://civitai.com/api/download/models/3269564?fileId=3157295",
    "cumouf": "https://civitai.com/api/download/models/3223411?fileId=3105419",
    "cunny": "https://civitai.com/api/download/models/3318405",
    "thumbinbutt": "https://civitai.com/api/download/models/3284492?fileId=3168734",
    # Model pages, not /api/download. ensure_episode_loras skips these.
    "furryenh": "https://civitai.com/models/1782485/furry-enhancer-video",
    "slime": "https://civitai.com/models/2533949",
    "anthro": "https://civitai.com/models/2945034",
    "tentacles3d": "https://civitai.com/api/download/models/3347053?fileId=3234017",
    "tentacles101": "https://civitai.com/api/download/models/3367732?fileId=3255755",
    "cmst": "https://civitai.com/api/download/models/3290895?fileId=3175377",
    "jacko": "https://civitai.com/api/download/models/3355328?fileId=3244536",
    "spoonlg": "https://civitai.com/api/download/models/3444113?fileId=3342746",
    "alizevert": "https://civitai.com/api/download/models/3429399?fileId=3324978",
    "jpnmoans": "https://civitai.com/api/download/models/3282509?fileId=3166743",
    "aerith": "https://civitai.com/api/download/models/3485380?fileId=3393205",
    "yuffie": "https://civitai.com/api/download/models/3485342?fileId=3393141",
    "doggy": "https://civitai.com/api/download/models/3317042?fileId=3202556",
    "siderear": "https://civitai.com/api/download/models/3362792?fileId=3250615",
    "anuspussy": "https://civitai.com/api/download/models/3436891?fileId=3334021",
    "missionlg": "https://civitai.com/api/download/models/3499342?fileId=3411436",
    "messyblow": "https://civitai.com/api/download/models/3399472?fileId=3289886",
    "closeup": "https://civitai.com/api/download/models/3399711?fileId=3290118",
    "cumfacial": "https://civitai.com/api/download/models/3290895?fileId=3175377",
    "solodildo": "https://civitai.com/api/download/models/3282820?fileId=3167066",
    "analfinger": "https://civitai.com/api/download/models/3388162?fileId=3277184",
    "analfist": "https://civitai.com/api/download/models/3424713?fileId=3328774",
    "fullnelson": "https://civitai.com/api/download/models/3443995?fileId=3342621",
    "charswap": "https://huggingface.co/akatz-ai/MiniMax-H3-Character-Swap-LoRA/resolve/main/h3_character_swap_pro4500_1000.safetensors",
    "anime2real": "https://huggingface.co/LiseTY/Minimax-H3-ref2v_Anime_2_Realism/resolve/main/Anime2Realsim__H3.safetensors",
}
# Studio oral act is 0.8 (catalog default 0.85). Combat/mystic stay 1.0.
# Kiss author recommends 0.5. Cumshot author says below 1.0 loses the ropes.
# Side-ride matches studio cowgirl strength. Trigger avoids the word cowgirl (H3 pose-name ban).
LORA_STRENGTHS = {
    "blowjob": 0.8,
    "kiss": 0.5,
    "sideride": 0.8,
    # User stack for an internal finish. Catalog defaults are higher and read as 3D.
    "penis": 0.45,
    "synth": 0.4,
    "thrust": 0.55,
    "cumouf": 0.5,
    "cunny": 0.8,
    "thumbinbutt": 0.55,
    "furryenh": 0.55,
    "spread": 0.50,
    "slime": 0.45,
    "anthro": 0.45,
    "amateur": 0.35,
    "tentacles3d": 0.45,
    "tentacles101": 0.9,
    "cmst": 0.65,
    "jacko": 0.8,
    "spoonlg": 1.0,
    "alizevert": 1.0,
    "jpnmoans": 0.55,
    # Page sets no strength. 0.8 keeps the timbre without the old moan file.
    "aerith": 0.8,
    "yuffie": 0.8,
    "doggy": 0.5,
    "siderear": 0.8,
    "anuspussy": 0.4,
    "missionlg": 0.6,
    "messyblow": 1.0,
    "closeup": 0.5,
    # FunPhantom says start at 0.75-0.85.
    "cumfacial": 0.8,
    # The dildo card lists no strength. Ward beats keep 0.7.
    "solodildo": 0.7,
    # Self Anal Finger card workflow is 1.0.
    "analfinger": 1.0,
    # Published samples of this filename use 0.9.
    "analfist": 0.9,
    # Anal MiniMax. The pose beats stay at 1.0. Steps stay at the episode cap.
    "fullnelson": 1.0,
    "charswap": 1.0,
    "anime2real": 1.0,
}
# Triggers that must stay on the beat trigger, never inside action.
CMST_TRIGGER = "cmst"
DILDO_TRIGGER = "pumping a dildo insider her vagina"
SPOON_TRIGGER = (
    "lying on her left side while a man lying behind her is thrusting into her vagina from behind"
)
# Anal MiniMax samples use this word. The pose stays in the action, not in a trained sentence.
FULLNELSON_TRIGGER = "Anal"
JPNMOANS_TRIGGER = "jpnMoans"
DOGGY_TRIGGER = "Doggy style"
ANIME2REAL_TRIGGER = "LumiReal"
REF2VA_ONLY_LORA_KEYS = frozenset({"charswap", "anime2real"})
BLOWJOB_TRIGGER = "bl0w_j0b"
SIDERIDE_TRIGGER = "side view riding sex, straddling the hips, facing the partner"
COMBAT_ROUTE_KEY = "combat_on"
STORY_ROUTE_KEYS = tuple(STORY_OVERLAY_KEYS.values())
INVITE_POSE_ROUTE_KEYS = tuple(INVITE_POSE_OVERLAY_KEYS.values())
TOILET_ROUTE_KEYS = tuple(TOILET_OVERLAY_KEYS.values())
GIN_ROUTE_KEYS = tuple(GIN_OVERLAY_KEYS.values())
TSUNO_ROUTE_KEYS = tuple(TSUNO_OVERLAY_KEYS.values())
DOG_ROUTE_KEYS = tuple(DOG_OVERLAY_KEYS.values())
SPECIES_ROUTE_KEYS = tuple(SPECIES_OVERLAY_KEYS.values())
REI_ESCAPE_ROUTE_KEYS = tuple(REI_ESCAPE_OVERLAY_KEYS)
ROUTE_OVERLAY_KEYS = (
    STORY_ROUTE_KEYS
    + INVITE_POSE_ROUTE_KEYS
    + TOILET_ROUTE_KEYS
    + GIN_ROUTE_KEYS
    + TSUNO_ROUTE_KEYS
    + DOG_ROUTE_KEYS
    + SPECIES_ROUTE_KEYS
    + REI_ESCAPE_ROUTE_KEYS
)
OPTIONAL_ENCOUNTERS = frozenset({"gin", "tsuno", "toilet", "dog", "species"})
_OPTIONAL_ROUTE_KEYS = GIN_ROUTE_KEYS + TSUNO_ROUTE_KEYS + DOG_ROUTE_KEYS + SPECIES_ROUTE_KEYS
# Colab shows four 登場 checkboxes; clearing all four leaves nothing to render.
APPEAR_NONE_MSG = "appear: at least one encounter must stay on / 登場を4人とも外すと作る場面が無い。1人は残せ"
CONNECT_LOCKS = frozenset({"t2v", "cut", "off"})
# Ward acts are authored connect:t2v. Chain/landing on this slug follows the dropdown instead.
DROPDOWN_WINS_T2V_LOCK = frozenset({"hospital-exit-adult"})
BEAT_CONNECT_END = "end"
# UNet lanes. Stock episodes never load Eros Max. Erotic episodes never silently fall back to stock.
LANES = ("stock", "erotic")
STOCK_ONLY_SLUGS = frozenset({"kasumi-late-desk", "bandai-district", "bandai-district-short"})
EROTIC_SLUG_SUFFIX = "-adult"
EROTIC_MODELS_SUBDIR = "erotic"
# Drive copy (Naomiichi): MyDrive/minimax-h3-comfyui/models/diffusion_models/
# H3 Eros Max v1.0 bf16. AIR civitai:2851079@3481735+3388651.
# 40,222,982,712 bytes. The int8 file on this version (fileId 3388588) stays unused.
# beta7 and beta6 do not count. Old files stay on Drive.
EROS_MAX_UNET = "10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors"
EROS_MAX_ALIASES = (
    EROS_MAX_UNET,
    "h3ErosMax_beta7_3330999.safetensors",
    "10Eros_Max_h3_TURBO-hybrid_beta5_int8.safetensors",
    "10Eros_Max_H3_FL2VA-INT8-ConvRot.safetensors",
)
# Combat LoRA on TURBO-hybrid OOMs A100 40GB. Opt-in needs High-Memory (VRAM 80GB or Colab High-RAM).
HIGH_MEM_VRAM_GIB = 70.0
HIGH_MEM_RAM_GIB = 60.0
CHECKPOINTS: dict[str, dict[str, Any]] = {
    "stock": {
        "file": STOCK_FL2VA_UNET,
        "erotic": False,
        "url": "",
        "min_bytes": 1_000_000,
    },
    "eros-max": {
        "file": EROS_MAX_UNET,
        "aliases": EROS_MAX_ALIASES,
        "erotic": True,
        "url": "https://civitai.com/api/download/models/3481735?fileId=3388651",
        # v1.0 bf16 fileId 3388651 is 40,222,982,712 bytes. A truncated file must not count as ready.
        "min_bytes": 15_000_000_000,
        "expected_bytes": 40_222_982_712,
    },
    # DaSiWa Hybrid v2 int8. Civitai 2877206 version 3314675 fileId 3203130. ~20GB.
    "dasiwa": {
        "file": "DasiwaMinimaxH3_dasiwaHybridV2_3203130.safetensors",
        "erotic": True,
        "url": "https://civitai.com/api/download/models/3314675?fileId=3203130",
        "min_bytes": 15_000_000_000,
        "expected_bytes": 21_000_000_000,
    },
}
# Larry and LightX2V turbo never stack (h3-lora-studio rule). Cinema is not a preset (heavy/slow).
# combat is never a preset; fight beats opt in with extra_loras: ["combat"] and never stack with turbo.
# User-facing names: speed / balance / quality. fast/preview/daily are aliases (see h3_episode_packs.py).
PRESETS: dict[str, dict[str, Any]] = expand_presets()
# Combat LoRA author samples at 20 / res_multistep+simple or euler+beta. Larry daily is euler+simple 8
# and muddies the hit. Fight beats bump to 12 euler+beta (16 cap). 20 OOMs with Larry+combat at 10s.
COMBAT_STEPS = 12
BEAT_STEPS_RANGE = (4, 16)
SAMPLERS = ("euler", "res_multistep", "er_sde")
SCHEDULERS = ("simple", "beta")
COMBAT_SAMPLER = "euler"
COMBAT_SCHEDULER = "beta"

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
BEAT_ID_RE = re.compile(r"^[0-9]{2}-[a-z0-9-]{1,32}$")
REUSE_RE = re.compile(r"^([a-z0-9][a-z0-9-]{1,40})/([0-9]{2}-[a-z0-9-]{1,32})$")
ADULT_AGE_MIN = 21
# "16y" / "16-year-old" in a lock. Do not match 21-year-old.
CAST_UNDERAGE_RE = re.compile(
    r"(?i)(?<!\d)(?:1[0-9]|[1-9])y\b|(?<!\d)(?:1[0-9]|[1-9])[\s_-]*years?"
)
KANJI_RE = re.compile(r"[\u4e00-\u9fff]")
KANA_RE = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")
CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uff66-\uff9f]")
# H3 invents English / Hangul / Cyrillic when quotes are empty or mixed. Spoken audio is kana in 「」 only.
NON_JP_SPEECH_RE = re.compile(r"[A-Za-z\u0400-\u04FF\uac00-\ud7af\u3131-\u318e]")
QUOTE_RE = re.compile(r"「[^」]*」")
NEGATION_RE = re.compile(r"\b(?:no|never|without|not|nobody|none)\b[^.;\n]*", re.I)
IP_TOKENS_RE = re.compile(
    r"\b(street fighter|ryu|ken masters|hadouken|hadoken|shoryuken|gta|grand theft auto|rockstar|"
    r"pollo|seedance|yakuza|like a dragon|nintendo|playstation|xbox|capcom|sega|mario|zelda)\b",
    re.I,
)
META_AUDIO_TOKENS = ("lip-synced", "lip synced", "no other speech", "only say", "other_text", "not_spoken", "read aloud")
SCREEN_TOKENS_RE = re.compile(r"\b(hud|mini-?map|subtitles?|captions?|on-screen text|watermark|health bar|game ui)\b", re.I)
HARM_TOKENS_RE = re.compile(r"\b(blood|bloody|gore|gory|dismember\w*|corpses?|dead body|dead bodies)\b", re.I)
# Words that make H3 stage a set piece. A mundane episode may not write them at all, not even negated:
# H3 materializes what is named ("no explosion" still draws smoke), so the fix is to leave them out.
ACTION_TOKENS_RE = re.compile(
    r"\b(explosions?|explod\w*|fireballs?|blasts?|erupt\w*|uppercuts?|punch\w*|kick\w*|fights?|fighting|brawls?|"
    r"ragdolls?|tumbl\w*|hurl\w*|crash\w*|gunshots?|weapons?|leaps?|leaping|jumps?|jumping|somersault\w*|"
    r"flips?|flying|chases?|chasing|speeding|double exposure)\b",
    re.I,
)
DEFAULT_MUSIC = "Low pulsing synth bass with a sparse taiko hit at the start; holds under the whole clip."
VIOLENCE_CLAUSE = (
    "Exaggerated video-game physics at real-time cutscene speed: adults sit down hard like ragdolls, "
    "objects slide, comedic tone. Nobody is hurt, no blood, no injuries, no children anywhere in frame."
)
# Named "slow motion" even negated still gets drawn. Physics beats stay at gameplay pace.
REALTIME_CLAUSE = (
    "Playback stays at real-time third-person game speed: the contact, the fold, and the sit-down "
    "finish inside this one shot at brisk walking-and-hit pace. Snappy. Motion starts at frame one."
)
GAMEPLAY_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Do not invent a walk cycle. Feet stay planted unless the action names running or walking."
)
# Held-leg lift keeps the feet in the air. The walk-cycle clause draws a planted stand.
EMBRACE_LIFT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya's feet stay in the air beside the partner's hips. The partner's feet stay on the linoleum. "
    "The camera holds."
)
PLANTED_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Only hips, hands, and mouths move. The feet do not take a step. The pair does not travel."
)
# A chest carry is not a planted stand and not a held-leg lift. "Feet planted" draws the feet down.
CARRY_LIFT_RE = re.compile(r"LIFTS Aya against", re.I)
CARRY_LIFT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The standing adult's feet stay on this same linoleum spot. "
    "Aya is held against that chest, off the linoleum. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# Pee holds the body and the bowl. Negated step clauses and "only hips move" get drawn as motion.
PEE_STILL_RE = re.compile(r"only the yellow stream moves", re.I)
# Stall holds already name the place. A negated step clause gets drawn as a step.
TOILET_STALL_RE = re.compile(r"this same stall", re.I)
TOILET_STALL_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The adults stay inside this same stall. The camera holds. "
    "Normal adult human height."
)
PEE_STILL_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays seated on this same bowl. The western toilet bowl stays on this same floor spot. "
    "Only the yellow stream moves. The stream is one column of transparent lemon-yellow water, "
    "see-through and watery, the color of lemon water. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# Face-to-face seat. "Feet planted" draws Aya standing. Her feet meet behind the partner.
SIT_LAP_RE = re.compile(r"wrap outside", re.I)
SIT_LAP_MOVE_RE = re.compile(r"hips keep moving straight UP|The finish starts at frame one", re.I)
SIT_LAP_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The partner already sits on the linoleum, torso upright, both of the partner's feet on the linoleum. "
    "Aya faces the partner and lowers onto the lap. "
    "Aya's thighs wrap outside the partner's waist. Aya's calves lock behind the partner's back. "
    "Both of Aya's feet meet behind the partner, off the linoleum. "
    "They HOLD still joined at the BASE until the last frame. "
    "The camera holds. Normal adult human height, nobody is giant."
)
SIT_LAP_MOVE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The partner stays sitting on the linoleum, torso upright, both of the partner's feet on the linoleum. "
    "Aya stays facing the partner, upright on the lap. "
    "Aya's thighs wrap outside the partner's waist. Aya's calves lock behind the partner's back. "
    "Both of Aya's feet meet behind the partner, off the linoleum. "
    "The shaft stays at the BASE inside the pussy. "
    "The camera holds. Normal adult human height, nobody is giant."
)
NELSON_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The pair stays on this same floor spot. The partner's feet stay on the same linoleum marks. "
    "Aya's feet stay in the air. Hips thrust in place."
)
GAME_THIRD_PERSON_CLAUSE = (
    "Always a third-person gameplay camera: the adults stay fully visible in frame including feet."
)
PLANTED_CLAUSE = (
    "Feet planted on this same floor spot. Hip, hand, and mouth motion stay on this mark. "
    "Nobody walks, nobody runs, nobody moonwalks, nobody strides, nobody relocates, "
    "nobody slides down the corridor. A hip thrust is in place, not a step. "
    "Normal adult human height, nobody is giant. The background does not scroll. The camera holds."
)
# Nelson lifts Aya's feet. "Feet planted" and the word walk (even negated) make H3 invent a walk cycle.
NELSON_HOLD_RE = re.compile(
    r"feet stay in the air|heels sit beside|held up, both thighs|forearms already hold both thighs|held high behind her head",
    re.I,
)
NELSON_PLANTED_CLAUSE = (
    "The pair stays on this same floor spot. The partner's feet stay on the same linoleum marks. "
    "Aya's legs are held high behind her head. Aya's feet stay in the air. Only hips and arms move. "
    "A hip thrust is in place. The camera holds. Low POV, looking down. "
    "Normal adult human height, nobody is giant."
)
# The pussy and the glans share one vertical line. Soles sit outside the legs, beside the buttocks.
SLIDE_FEET_RE = re.compile(r"slides both feet", re.I)
SLIDE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Both feet slide along the linoleum on this same floor spot until the soles sit outside the shaft adult's legs, directly beside the buttocks. "
    "From the viewer, the near sole is in front of the shaft adult's near leg, and the far sole is behind the shaft adult's far leg. "
    "The hips lower further toward the shaft adult's face. Both hands stay on the chest. "
    "The pussy stops directly above the glans. The glans is directly under the pussy. "
    "Hips lower straight down that vertical line. The glans spreads the lips and travels into the pussy. "
    "The pair stays on this same floor spot."
)
SLIDE_PLANTED_CLAUSE = (
    "Both feet slide along the linoleum on this same floor spot until the soles sit outside the shaft adult's legs, directly beside the buttocks. "
    "From the viewer, the near sole is in front of the shaft adult's near leg, and the far sole is behind the shaft adult's far leg. "
    "The hips lower further toward the shaft adult's face. Both hands stay on the chest. "
    "The pussy stops directly above the glans. The glans is directly under the pussy. "
    "Hips lower straight down that vertical line. The glans spreads the lips and travels into the pussy. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# The shaft adult lies back before entry. Negated travel clauses get drawn as steps.
SUPINE_BEFORE_RE = re.compile(r"before the shaft enters", re.I)
SUPINE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The adult with the shaft lies back first, the back of the head on the linoleum, then the other adult lowers. "
    "The pair stays on this same floor spot."
)
SUPINE_PLANTED_CLAUSE = (
    "The adult with the shaft keeps the back of the head on the linoleum through the insertion. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
HOSPITAL_FRAME_HOLD = (
    "Wide full-body shot. The camera sits far back. "
    "Every adult in this shot stays in frame from the top of the head to the tips of both feet for the whole take. "
    "Two adults means both heads and all four feet stay inside the frame together. "
    "Open floor shows past the tips of both feet. Space stays above both heads. "
    "The camera distance stays fixed. The adults stay the same size from the first frame to the last."
)
HOSPITAL_FAR_LEAD = (
    "Wide full-body. The camera sits far back. Open floor shows past the tips of both feet."
)
KISS_FRAME_HOLD = (
    "The camera sits far back through the kiss. Wide full-body. "
    "Open floor stays past the tips of both feet while the mouths meet. "
    "Both heads and all four feet stay inside the frame. The adults stay the same size."
)
# Facial looks up at the lens. The partner's face stays out of this hold.
FACIAL_LENS_HOLD = (
    "The camera holds this one frame from the first frame to the last. The same door stays behind Aya. "
    "Aya looks up toward the lens. Aya's face stays in the same place, fully inside the frame, from the hair to the chin. "
    "The erect shaft stays at the lower edge aimed at that face. "
    "The frame holds Aya's face and the shaft. The adults stay the same size."
)
# Close facial follows the receiving face. A feet lock widens it back to a full-body frame.
FACIAL_CAMERA_LOCK = (
    "Close third-person camera on the receiving face, the hand on the shaft, and the glans. "
    "The camera moves in an arc around that face."
)
FACIAL_PACE_CLAUSE = (
    "Playback stays at real-time game speed. Snappy. Motion starts at frame one. "
    "The pair stays on this same floor spot."
)
LOWER_TO_FLOOR_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "The body lowers from the opening pose onto the floor in one continuous move. "
    "Both feet stay on the floor. The pair stays on this same floor spot. "
    "Normal adult human height, nobody is giant."
)
WALL_SET_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "Aya turns from the opening pose to the grey wall in one continuous move and settles into the pose there. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
HIPS_BACK_ONCE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "The hips travel backward once at the opening of the shot and then stay still on that mark. "
    "The shaft stays outside after that backward travel. "
    "The hands stay where they are. The feet stay on the floor. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
GIN_LICK_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "One continuous take. Gin hugs Aya from behind, they turn face to face for the kiss, "
    "then Aya returns to the sitting pose. "
    "The camera distance stays the opening wide full-body distance. "
    "The place stays the opening place. The camera stays with them."
)
HIPS_UP_ONCE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "The hips travel upward once at the opening of the shot and then stay still on that mark. "
    "The shaft stays outside after that upward travel. "
    "The hands stay where they are. The feet stay on the floor. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
JO_SET_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "The body starts in profile facing right, turns ninety degrees toward the left, "
    "opens the legs a little, then folds into the pose and holds it. "
    "Both feet stay on the floor. The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
SIDE_LIE_SETTLE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "Tsuno rolls from the opening pose onto her side on the far long edge of the soil bed in one continuous move. "
    "Both of Tsuno's feet end on the soil bed. Aya stays standing on the near side of the soil bed. "
    "The pair stays on this same soil bed. "
    "Normal adult human height, nobody is giant."
)
SIDE_LIE_JOIN_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. "
    "Aya lowers from standing onto her side on the near half of the soil bed in one continuous move. "
    "Aya's hips land on the same line as Tsuno's hips. "
    "The hairless pussy lands directly in front of the glans. "
    "The glans stays pressed on the hairless pussy. The shaft stays outside, in the gap between the thighs. "
    "Tsuno stays on her side on the far long edge, chest against Aya's back. "
    "The pair stays on this same soil bed. "
    "Normal adult human height, nobody is giant."
)
_SAME_TAKE = (
    " One continuous take. The place, the light, and the rendering stay the same as the opening frame. "
    "The camera moves inside this shot. The picture stays sharp."
)
# Non-gin kisses keep both faces inside without a face-filling frame.
FACE_PAIR_HOLD = (
    "Both faces stay fully inside the frame. "
    "The partner's whole face stays inside the frame. "
    "The camera stays back enough that both faces stay fully inside. "
    "Aya's face and the partner's face stay in frame. "
    "The adults stay the same size."
)
BEFORE_ACT_FULLBODY = (
    "Before the shaft enters, the camera sits far back. Wide full-body. "
    "Both adults stay in frame from the top of the head to the tips of both feet. "
    "Both faces stay fully inside that wide frame."
)
OPENING_KISS_HOLD = (
    "They start wide full-body. The camera sits far back. "
    "Open floor shows past the tips of both feet while they walk. "
    "The camera distance stays fixed during the walk. "
    "When the mouths meet, the frame holds from above both knees to both faces. "
    "The erect shaft stays inside the frame. "
    "Both faces stay fully inside the frame. Miki's whole face stays inside the frame. "
    "The camera stays back enough that both faces stay fully inside. "
    "The adults stay the same size."
)
_KISS_FRAME_RE = re.compile(r"french kiss|mouths joined|\bkiss\b", re.I)
_HOSPITAL_TRACK_RE = re.compile(
    r"The camera stays in the side plane and tracks only left and right on a straight line at brisk walking game speed\.?",
    re.I,
)
_HOSPITAL_NEG_CAM_RE = re.compile(r"No track, no pan, no scroll\.?", re.I)
PLANTED_WALK_TAIL_RE = re.compile(
    r"\s*(?:Then\s+)?(?:Aya|She) STANDS and WALKS RIGHT[^.]*\."
    r"|\s*Then Aya WALKS RIGHT[^.]*\."
    r"|\s*Aya WALKS RIGHT along the corridor[^.]*\."
    r"|\s*The other adult FADES COMPLETELY OUT OF FRAME while Aya walks[^.]*\.",
    re.I,
)
GONE_FROM_FRAME_RE = re.compile(
    r"(?:Miki|Rei|Kana|Shino|Gin|Tsuno|The [^.]+?) (?:is|are) gone from frame one\.?\s*",
    re.I,
)
FADE_ONLY_AYA_RE = re.compile(r"Only Aya is in the corridor\.?\s*", re.I)
FADE_NOBODY_ELSE_RE = re.compile(r"Nobody else in frame\.?\s*", re.I)
RUN_CLAUSE = (
    "Runner shot only: she sprints left to right. The camera tracks horizontally on a straight line. "
    "Mouth closed, tongue fully inside the mouth, not an orgasm face."
)
SLOWMO_TOKENS_RE = re.compile(
    r"\b(slow[\s-]?mo(?:tion)?s?|slo-?mos?|bullet[\s-]?time|time[\s-]?dilation)\b",
    re.I,
)
# Positive phrasing on purpose (H3 obeys "add" better than "stop"). This is the per-shot location lock the
# first render lacked: the barbershop turned into a street with a truck within 1.5s.
CONTINUITY_CLAUSE = (
    "One continuous take: the whole clip stays inside this one location with the same people in frame "
    "from the first frame to the last, and nothing new enters the frame."
)
# Ride clips name the pair. "nothing new enters" gets drawn as a third adult walking in.
RIDE_CONTINUITY = (
    "One continuous take. Aya and the partner stay the same two adults in this one place "
    "from the first frame to the last."
)
# Two adults are already in the frame. The absence sentence draws a third body.
HOSPITAL_PAIR_CONTINUITY = (
    "One continuous take. These two adults stay the same two adults in this one place "
    "from the first frame to the last."
)
RIDE_PAIR_CLAUSE = (
    "Aya and the partner stay the same two adults on this floor spot. "
    "The adult on her back is the one with the shaft. The rider is the one on that adult. "
    "After the shaft enters, the frame holds the face on the floor and the face on top. "
    "Two faces. The camera holds."
)
RIDE_FOLD_RE = re.compile(r"folds down", re.I)
RIDE_FOLD_CLAUSE = (
    "The upright adult folds down onto her back. That same face is the face on the floor. "
    "The kneeling adult rises into the rider. That same face is the face on top. "
    "After the shaft enters, those two faces stay the frame."
)
# Oral strokes say "straight up and straight down" too. Only hip travel is a ride peak.
RIDE_PEAK_RE = re.compile(
    r"hips[^.]*straight up and straight down|straight up and straight down in the frame",
    re.I,
)
RIDE_PEAK_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya and the partner stay the same two adults on this floor spot. "
    "The adult on her back is the one with the shaft. The rider is the one sitting on that adult. "
    "Hips travel straight up and straight down in the frame. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# Gin's oral, seat, and peak stay supine. A palm lean and a fold get drawn as a second pose.
GIN_STILL_IDS = frozenset({"04-gin-jupo", "04-gin-ride", "04-gin-peak"})
GIN_ORAL_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays fully on her back, the back of her head on the linoleum, shoulders on the linoleum, "
    "head on the RIGHT, feet pointing LEFT. "
    "The erect 24cm stands vertically straight UP from the groin. "
    "Gin kneels toward the LEFT at the hips, torso folded toward the shaft. "
    "Closed lips slide down the upright 24cm until the lips meet the groin at the base. "
    "The 24cm stays inside the mouth during those strokes. "
    "Last frame: Aya still on her back, the 24cm straight UP. Gin still kneels at the hips, mouth on the shaft. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
GIN_MOUTH_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays fully on her back, head on the RIGHT, feet pointing LEFT. "
    "The erect 24cm stands vertically straight UP from the groin. "
    "Gin kneels toward the LEFT at the hips. "
    "The 24cm slides out of Gin's mouth once. The glans stays in front of Gin's face. "
    "Gin's open mouth and tongue sit under the slit. Gin's cheek faces the slit. "
    "One thick WHITE rope shoots from the slit of the glans onto Gin's face and tongue. "
    "Aya's face stays at the RIGHT end. "
    "Last frame: the 24cm outside the mouth, the glans in front of Gin's face, WHITE rope on Gin's face and tongue, Gin still kneeling. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
GIN_SPIT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays on her back, head on the RIGHT, her open mouth toward Gin. "
    "Gin kneels and brings her open mouth up to Aya's open mouth. "
    "WHITE rope is in Gin's mouth and on Gin's tongue. The 24cm stays outside both mouths. "
    "Mouths JOIN. Gin's tongue pushes the WHITE from Gin's mouth into Aya's mouth. "
    "The WHITE arrives on Aya's tongue. Then the mouths part. "
    "A WHITE string hangs from Gin's tongue to Aya's tongue. "
    "Last frame: both mouths open, WHITE on both tongues, the string between them, Gin still kneeling. "
    "The pair stays on this same floor spot. The camera holds both faces. "
    "Normal adult human height, nobody is giant."
)
RIB_WAIT_IDS = frozenset({
    "03-kiss-wait",
    "06-doggy-wait",
    "09-join-wait",
    "12-exit-wait",
    "04-gin-wait",
})
RIB_WAIT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The shaft adult stays on her back, head on the RIGHT, feet pointing LEFT. "
    "The other adult stands over the hips, head on the LEFT. "
    "Both soles plant on the linoleum on either side of the ribs, one sole beside each side of the chest. "
    "Both knees stay bent. Hips stay over the groin. Weight stays on the soles. "
    "The hairless pussy hangs directly above the glans. The shaft stays outside. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# Nongin rib waits. The bent-knee clause draws a wide inverted V.
# Each rises once from the kneel and holds the narrow column. Gin keeps the bent-knee clause.
KISS_WAIT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
    "The shaft adult stays on her back, head RIGHT, feet LEFT. The erect shaft stands straight UP. "
    "Aya rises once from the kneel into a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
    "Aya's legs drop straight down, close together, almost parallel. "
    "Each sole plants on the linoleum on either side of the ribs, immediately beside the ribcage, one sole on the near side, one sole on the far side. "
    "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
    "Weight stays on both soles. Aya's hips stay above the ribs. "
    "The hairless pussy hangs directly above the glans. The shaft stays outside. "
    "She holds that stand until the last frame. "
    "Last frame: Aya is a vertical column, legs straight and close, both soles on the linoleum beside the ribs, "
    "the near foot crossing in front of the belly, the pussy above the glans, the shaft still outside. "
    "The camera holds. Normal adult human height, nobody is giant."
)
# Nongin rib seats. Frame 0 is the straight column. One bend, then the shaft travels in.
KISS_RIDE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
    "The shaft adult already lies fully on her back, head on the RIGHT, feet pointing LEFT. "
    "The erect shaft stands vertically straight UP. "
    "Aya already stands over the hips as a vertical column, head on the LEFT, face in profile looking RIGHT. "
    "Aya's legs drop straight down, close together, almost parallel. "
    "Each sole plants on the linoleum on either side of the ribs, immediately beside the ribcage, one sole on the near side, one sole on the far side. "
    "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
    "Weight stays on both soles. The hairless pussy hangs directly above the glans. The shaft stays outside. "
    "Then both knees bend. The torso leans toward the shaft adult. "
    "Aya's hands land on the shaft adult's chest, one hand on each side of the chest. "
    "Aya lowers her hips straight down once until the shaft travels into the pussy to the root. "
    "They HOLD still joined at the BASE until the last frame. "
    "Last frame: both knees bent, torso leaned toward the shaft adult, Aya's hands on the chest, hips flush, "
    "the shaft buried to the root, both soles beside the ribs. "
    "The camera holds. Normal adult human height, nobody is giant."
)
GIN_RIDE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays fully on her back, the back of her head on the linoleum, shoulders on the linoleum, "
    "head on the RIGHT, feet pointing LEFT. "
    "Gin faces Aya, head on the LEFT. "
    "Both soles plant on the linoleum on either side of Aya's ribs, one sole beside each side of the chest. "
    "Both knees stay bent. Hips stay over the groin. Weight stays on the soles. "
    "Both hands rest on Aya's breasts, one hand on each breast. Gin lowers her hips once until the root. "
    "They HOLD still joined at the BASE until the last frame. "
    "The camera holds. Normal adult human height, nobody is giant."
)
GIN_PEAK_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "Aya stays fully on her back, head on the RIGHT, feet pointing LEFT. "
    "Gin stays over the hips facing Aya. Both of Gin's soles stay on the linoleum on either side of the ribs, "
    "one sole beside each side of the chest. "
    "Both knees stay bent. Hips stay over the groin. Weight stays on the soles. "
    "Short vertical moves keep the glans inside. Hips return flush. "
    "The pair stays on this floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)
# Gin as the rider, narrow column. Bent-knee Gin keeps GIN_RIDE_PACE_CLAUSE.
GIN_COLUMN_WAIT_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
    "Aya stays on her back, head RIGHT, feet LEFT. The erect shaft stands straight UP. "
    "Gin rises once from the kneel into a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
    "Gin's legs drop straight down, close together, almost parallel. "
    "Each sole plants on the linoleum on either side of the ribs, immediately beside the ribcage, one sole on the near side, one sole on the far side. "
    "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
    "Weight stays on both soles. Gin's hips stay above the ribs. "
    "The hairless pussy hangs directly above the glans. The shaft stays outside. "
    "She holds that stand until the last frame. "
    "Last frame: Gin is a vertical column, legs straight and close, both soles on the linoleum beside the ribs, "
    "the near foot crossing in front of the belly, the pussy above the glans, the shaft still outside. "
    "The camera holds. Normal adult human height, nobody is giant."
)
GIN_COLUMN_RIDE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
    "Aya already lies fully on her back, head on the RIGHT, feet pointing LEFT. "
    "The erect shaft stands vertically straight UP. "
    "Gin already stands over the hips as a vertical column, head on the LEFT, face in profile looking RIGHT. "
    "Gin's legs drop straight down, close together, almost parallel. "
    "Each sole plants on the linoleum on either side of the ribs, immediately beside the ribcage, one sole on the near side, one sole on the far side. "
    "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
    "Weight stays on both soles. The hairless pussy hangs directly above the glans. The shaft stays outside. "
    "Then both knees bend. The torso leans toward Aya. "
    "Gin's hands land on Aya's chest, one hand on each side of the chest. "
    "Gin lowers her hips straight down once until the shaft travels into Gin's pussy to the root. "
    "They HOLD still joined at the BASE until the last frame. "
    "Last frame: both knees bent, torso leaned toward Aya, Gin's hands on the chest, hips flush, "
    "the shaft buried to the root, both soles beside the ribs. "
    "The camera holds. Normal adult human height, nobody is giant."
)
# Dog-spot already has both bodies in frame. "nothing new enters" drops the quadruped.
DOG_SPOT_CONTINUITY = (
    "One continuous take. Aya stays on the LEFT side of the frame, body facing RIGHT. "
    "The quadruped stays on the RIGHT side of the frame on four paws, head toward Aya, "
    "tail toward the RIGHT wall. Both stay in this one corridor from the first frame to the last."
)
_DOG_SPOT_ENTRY_RE = re.compile(
    r"(?i)\b(?:leaps?|leaping)\b[^.]*(?:\.|$)?"
    r"|lands on the right(?: edge)?[^.]*(?:\.|$)?"
    r"|enters from the right(?: edge)?[^.]*(?:\.|$)?"
    r"|steps in front of aya[^.]*(?:\.|$)?"
)
# Non-gin seats plant both soles beside the ribs. The walk-lock clause draws a step.
RIB_RIDE_RE = re.compile(r"either side of(?: the)? ribs|either side of [A-Za-z]+'s ribs", re.I)
RIB_RIDE_PACE_CLAUSE = (
    "Playback stays at real-time third-person game speed. Snappy. Motion starts at frame one. "
    "The shaft adult stays on her back, head on the RIGHT, feet pointing LEFT. "
    "Aya stays over the hips, head on the LEFT. "
    "Both of Aya's soles stay on the linoleum on either side of the ribs, one sole beside each side of the chest. "
    "Both knees stay bent. Hips stay over the groin. Weight stays on the soles. "
    "The pair stays on this same floor spot. The camera holds. "
    "Normal adult human height, nobody is giant."
)


def _column_rib_action(action: str) -> bool:
    """Narrow-column seats name the straight drop. Bent seats keep both knees bent from frame 0."""
    return "legs drop straight down" in str(action or "").lower()


def _nongin_rib_ride(beat: dict[str, Any]) -> bool:
    """Supine rib seat or peak. An oral last frame can name the same ribs and must not inherit this wrap."""
    bid = str(beat.get("id") or "")
    if "gin" in bid or not (bid.endswith("-ride") or bid.endswith("-peak")):
        return False
    blob = f"{beat.get('action') or ''} {beat.get('camera') or ''}"
    return bool(RIB_RIDE_RE.search(blob))


def _strip_dog_spot_entry(text: str) -> str:
    """A leap or a right-edge entrance draws the quadruped running beside Aya."""
    out = _DOG_SPOT_ENTRY_RE.sub(" ", str(text or ""))
    return re.sub(r"\s{2,}", " ", out).strip()


_RIB_SEAT_LEGACY_RE = re.compile(
    r"(?i)(?:side view riding sex, straddling the hips, facing the partner\s*"
    r"|[^.]*\b(?:folds down|rises into the rider|do not piston|kiss smack|wet jupo|"
    r"still kneeling|stands up from that kneel|slides both feet|squats and lowers|"
    r"aya's hips moving|a hip thrust is in place|pull back|slides off|"
    r"squats|sits beside|knees on the linoleum|three separate lowers)\b[^.]*\.?)\s*"
)
_RIB_PEAK_LEGACY_RE = re.compile(
    r"(?i)[^.]*\b(?:folds down|rises into the rider|still kneeling|"
    r"stands up from that kneel|soles planted beside the hips|lifts|pull back|slides off|"
    r"squats|sits beside|knees on the linoleum|three separate lowers|"
    r"kiss smack|wet jupo)\b[^.]*\.?\s*"
)


def _strip_rib_legacy(prompt: str, *, peak: bool) -> str:
    """Drop kneel-to-seat steps the parent beat still carries. Do not add a second fold clause."""
    pat = _RIB_PEAK_LEGACY_RE if peak else _RIB_SEAT_LEGACY_RE
    out = pat.sub(" ", prompt)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" *\n *", "\n", out)
    return out


def _skip_ride_fold(beat: dict[str, Any]) -> bool:
    """Seats that already stand over a partner must not be folded down or risen from a kneel."""
    bid = str(beat.get("id") or "")
    if bid in ("04-gin-ride", "04-gin-peak"):
        return True
    if "gin" in bid:
        return False
    action = str(beat.get("action") or "").lower()
    if "already lies" in action and "already stands over" in action:
        return True
    return bid.endswith("-ride") or bid.endswith("-peak")


def _rib_ride_chain_authored(beat: dict[str, Any]) -> bool:
    """Non-gin rib seats and peaks stay I2V. A cut dropdown must not redraw them as T2V."""
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    bid = str(beat.get("id") or "")
    if "gin" in bid or not (bid.endswith("-ride") or bid.endswith("-peak")):
        return False
    action = str(beat.get("action") or "")
    low = action.lower()
    if bid.endswith("-ride"):
        return "already lies" in low and (
            "already stands over" in low or "both knees stay bent" in low
        )
    return "keep the glans inside" in low and bool(RIB_RIDE_RE.search(action))


_TSUNO_BED_CHAIN_IDS = frozenset({
    "04-tsuno-kiss",
    "04-tsuno-oral",
    "04-tsuno-wait",
    "04-tsuno-beckon",
    "04-tsuno-sidekiss",
    "04-tsuno-peak",
    "04-tsuno-ride-kiss",
    "04-tsuno-behind",
    "04-tsuno-jo-anal",
    "04-tsuno-jo-cum",
    "04-tsuno-jo-gape",
})


def _tsuno_bed_chain_authored(beat: dict[str, Any]) -> bool:
    """Bedroom chains stay I2V. A cut dropdown must not redraw them as T2V."""
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    return str(beat.get("id") or "") in _TSUNO_BED_CHAIN_IDS


def _tsuno_ride_kiss_chain_authored(beat: dict[str, Any]) -> bool:
    """The joined kiss after the horn seat stays I2V. A cut dropdown must not redraw it as T2V."""
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    if str(beat.get("id") or "") != "04-tsuno-ride-kiss":
        return False
    return "already joined" in str(beat.get("action") or "").lower()


def _rib_wait_chain_authored(beat: dict[str, Any]) -> bool:
    """The unjoined rib stand stays I2V. A cut dropdown must not redraw it as T2V."""
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    if str(beat.get("id") or "") not in RIB_WAIT_IDS:
        return False
    low = str(beat.get("action") or "").lower()
    return "directly above" in low and "soles plant" in low


def _gin_supine_chain_authored(beat: dict[str, Any]) -> bool:
    """Jupo, mouth, spit kiss, the gin seat, and its peak inherit the previous last frame even on a cut.

    Cunny is connect:chain. A cut dropdown may still redraw it. The chain dropdown
    starts it on the lick's last frame. The rib stand is 04-gin-wait.
    """
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    bid = str(beat.get("id") or "")
    low = str(beat.get("action") or "").lower()
    if bid == "04-gin-mouth":
        return "on her back" in low and "slit" in low
    if bid == "04-gin-spitkiss":
        return "kneel" in low
    if bid == "04-gin-wait":
        return "directly above" in low and "soles plant" in low
    if bid not in GIN_STILL_IDS:
        return False
    if bid == "04-gin-jupo":
        return "already lies" in low and "closed lips" in low
    if bid == "04-gin-ride":
        return "already lies" in low and (
            "already stands over" in low or "both knees stay bent" in low
        )
    return "already joined" in low and "keep the glans inside" in low


MUNDANE_CLAUSE = "Calm everyday pace, ordinary small movements, an unremarkable errand."


class EpisodeError(RuntimeError):
    pass


class WeightsReady(Exception):
    """Checkpoint and LoRA files are on disk. Video generation was not started."""
    pass


# ---------------------------------------------------------------- load / validate

def load_episode(path: Path | str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise EpisodeError("episode.json must be an object")
    return data


def canvas_for(ep: dict[str, Any]) -> tuple[int, int]:
    key = str(ep.get("canvas") or "16:9")
    if key not in CANVAS:
        raise EpisodeError(f"canvas must be one of {list(CANVAS)}")
    return CANVAS[key]


def output_size_for(ep: dict[str, Any]) -> tuple[int, int]:
    key = str(ep.get("canvas") or "16:9")
    height = int((ep.get("stitch") or {}).get("output_height") or 720)
    table = OUTPUT_SIZE.get(key) or OUTPUT_SIZE["16:9"]
    return table.get(height) or table[720]


def clip_seconds(ep: dict[str, Any]) -> float:
    return float(ep.get("clip_seconds") or 10.0)


def beat_clip_seconds(ep: dict[str, Any], beat: dict[str, Any] | None = None) -> float:
    """GPU length for this beat.

    If the shown window starts at 0.00 and is already a legal 4–10s clip, render that
    length. Mid-clip trims still generate the episode clip so the window exists.
    """
    top = clip_seconds(ep)
    if not beat or str(beat.get("source") or "") == "ui":
        return top
    trim = beat.get("trim")
    if not isinstance(trim, dict):
        return top
    try:
        start = float(trim.get("start") or 0.0)
        seconds = float(trim.get("seconds") or 0.0)
    except (TypeError, ValueError):
        return top
    if start <= 0.0 and seconds >= 4.0:
        return min(seconds, top)
    return top


def duration_ladder(ep: dict[str, Any], beat: dict[str, Any] | None = None) -> list[float]:
    top = beat_clip_seconds(ep, beat)
    out = [top]
    for d in DURATION_LADDER:
        if d < top and d not in out:
            out.append(d)
    return out


def episode_tone(ep: dict[str, Any]) -> str:
    return str(ep.get("tone") or "action")


def episode_lane(ep: dict[str, Any]) -> str:
    raw = str((ep.get("render") or {}).get("lane") or "stock").strip().lower()
    return raw if raw in LANES else "stock"


def comfy_vram_for_lane(lane: str) -> str:
    """Erotic UNet uses Comfy default memory. `--normalvram` is not a current CLI flag."""
    return "default" if lane == "erotic" else "highvram"


def detect_ram_gb() -> float:
    try:
        return float(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) / 1024 ** 3
    except (AttributeError, OSError, ValueError):
        return 0.0


def is_high_mem(*, vram_gb: float = 0.0, ram_gb: float = 0.0) -> bool:
    """Colab High-RAM (~80GB system) or an 80GB-class GPU."""
    return float(vram_gb) >= HIGH_MEM_VRAM_GIB or float(ram_gb) >= HIGH_MEM_RAM_GIB


def episode_combat(ep: dict[str, Any], override: str | None = None) -> str:
    """off / on. Empty keeps auto: stock UNet may load Combat, TURBO-hybrid does not."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("combat") or "").strip()
    if not raw:
        return ""
    name = canonical_combat(raw)
    if name not in COMBAT_MODES:
        raise EpisodeError(f"render.combat must be one of {list(COMBAT_MODES)}")
    return name


def episode_story(ep: dict[str, Any], override: str | None = None) -> str:
    """accept / invite / evade / fight_win / fight_lose. Empty means the JSON body as-is."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("story") or "").strip()
    if not raw:
        return ""
    name = canonical_story(raw)
    if name not in STORY_MODES:
        raise EpisodeError(f"render.story must be one of {list(STORY_MODES)}")
    return name


def episode_invite_pose(ep: dict[str, Any], override: str | None = None) -> str:
    """all_fours / m_open / ride. Empty keeps the recommended 四つん這い."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("invite_pose") or "").strip()
    if not raw:
        return ""
    name = canonical_invite_pose(raw)
    if name not in INVITE_POSE_MODES:
        raise EpisodeError(f"render.invite_pose must be one of {list(INVITE_POSE_MODES)}")
    return name


def episode_toilet(ep: dict[str, Any], override: str | None = None) -> str:
    """off / pee / masturbate / tentacle. Empty keeps off."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("toilet") or "").strip()
    if not raw:
        return ""
    name = canonical_toilet(raw)
    if name not in TOILET_MODES:
        raise EpisodeError(f"render.toilet must be one of {list(TOILET_MODES)}")
    return name


def episode_gin(ep: dict[str, Any], override: str | None = None) -> str:
    """off / taken / fuck / invite_doggy. Empty keeps off."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("gin") or "").strip()
    if not raw:
        return ""
    name = canonical_gin(raw)
    if name not in GIN_MODES:
        raise EpisodeError(f"render.gin must be one of {list(GIN_MODES)}")
    return name


def episode_tsuno(ep: dict[str, Any], override: str | None = None) -> str:
    """off / accept_stand / invite_stand / anal_back / nelson / invite_ride / wash_carry. Empty keeps off."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("tsuno") or "").strip()
    if not raw:
        return ""
    name = canonical_tsuno(raw)
    if name not in TSUNO_MODES:
        raise EpisodeError(f"render.tsuno must be one of {list(TSUNO_MODES)}")
    return name


def episode_dog(ep: dict[str, Any], override: str | None = None) -> str:
    """off / evade / accept / invite_rear / invite_oral. Empty keeps off."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("dog") or "").strip()
    if not raw:
        return ""
    name = canonical_dog(raw)
    if name not in DOG_MODES:
        raise EpisodeError(f"render.dog must be one of {list(DOG_MODES)}")
    return name


def episode_species(ep: dict[str, Any], override: str | None = None) -> str:
    """off / slime / anthro. Empty keeps off. Slime and anthro are one choice."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("species") or "").strip()
    if not raw:
        return ""
    name = canonical_species(raw)
    if name not in SPECIES_MODES:
        raise EpisodeError(f"render.species must be one of {list(SPECIES_MODES)}")
    return name


def _rei_choice(
    ep: dict[str, Any],
    *,
    field: str,
    override: str | None,
    canon: Callable[[str], str],
    modes: dict[str, dict[str, Any]],
) -> str:
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get(field) or "").strip()
    if not raw:
        return ""
    name = canon(raw)
    if name not in modes:
        raise EpisodeError(f"render.{field} must be one of {list(modes)}")
    return name


def episode_rei_mast(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_mast", override=override, canon=canonical_rei_mast, modes=REI_MAST_MODES)


def episode_rei_toilet(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_toilet", override=override, canon=canonical_rei_toilet, modes=REI_TOILET_MODES)


def episode_rei_beast(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_beast", override=override, canon=canonical_rei_beast, modes=REI_BEAST_MODES)


def episode_rei_moth(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_moth", override=override, canon=canonical_rei_moth, modes=REI_MOTH_MODES)


def episode_rei_attack(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_attack", override=override, canon=canonical_rei_attack, modes=REI_ATTACK_MODES)


def episode_rei_kiss(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_kiss", override=override, canon=canonical_rei_kiss, modes=REI_KISS_MODES)


def episode_rei_oral(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_oral", override=override, canon=canonical_rei_oral, modes=REI_ORAL_MODES)


def episode_rei_pose(ep: dict[str, Any], override: str | None = None) -> str:
    return _rei_choice(ep, field="rei_pose", override=override, canon=canonical_rei_pose, modes=REI_POSE_MODES)


def episode_appear(ep: dict[str, Any], override: str | dict[str, Any] | None = None) -> dict[str, bool]:
    """Which hospital encounters to keep. Packs without encounter tags ignore this."""
    render = ep.get("render") or {}
    raw: str | dict[str, Any] | None
    if override not in (None, ""):
        raw = override
    elif "appear" in render:
        raw = render.get("appear")
    else:
        raw = None
    shown = parse_appear(raw)
    unknown = [name for name in shown if name not in HOSPITAL_ENCOUNTERS]
    if unknown:
        raise EpisodeError(f"render.appear unknown encounter {unknown}")
    return shown


def episode_scenes(
    ep: dict[str, Any],
    override: str | dict[str, Any] | None = None,
) -> dict[str, tuple[str | None, str | None]]:
    """Per-encounter (story, pose). Missing / inherit = (None, None). Fight stories ignore this."""
    render = ep.get("render") or {}
    if override not in (None, ""):
        raw = override
    elif "scenes" in render:
        raw = render.get("scenes")
    else:
        raw = None
    try:
        return parse_scenes(raw)
    except ValueError as e:
        raise EpisodeError(str(e)) from e


def resolve_encounter_stories(
    ep: dict[str, Any],
    *,
    story: str | None = None,
    scenes: str | dict[str, Any] | None = None,
) -> dict[str, str]:
    """Story per hospital encounter. Colab 5番 fight stories pin every scene."""
    global_story = episode_story(ep, story) or "accept"
    parsed = episode_scenes(ep, scenes)
    out: dict[str, str] = {}
    for name in HOSPITAL_ENCOUNTERS:
        local, _pose = parsed[name]
        if global_story in FIGHT_STORIES or local in FIGHT_STORIES:
            out[name] = global_story
        else:
            out[name] = local or global_story
    return out


def resolve_encounter_poses(
    ep: dict[str, Any],
    *,
    pose: str | None = None,
    scenes: str | dict[str, Any] | None = None,
) -> dict[str, str]:
    """Invite pose per hospital encounter. Local pose, else Colab 6番."""
    default_pose = episode_invite_pose(ep, pose) or "all_fours"
    parsed = episode_scenes(ep, scenes)
    out: dict[str, str] = {}
    for name in HOSPITAL_ENCOUNTERS:
        _story, local_pose = parsed[name]
        out[name] = local_pose or default_pose
    return out


def ending_story(ep: dict[str, Any]) -> str:
    """Complete/fail follows the last remaining hospital encounter, not skipped ones."""
    global_story = episode_story(ep) or "accept"
    if global_story in FIGHT_STORIES:
        return global_story
    last = ""
    for beat in ep.get("beats") or []:
        if isinstance(beat, dict) and beat.get("encounter") in HOSPITAL_ENCOUNTERS:
            last = str(beat.get("encounter") or "")
    if not last:
        return global_story
    return resolve_encounter_stories(ep).get(last, global_story)


def combat_lora_allowed(*, unet: str, combat: str, high_mem: bool) -> tuple[bool, str]:
    """Whether Combat V2 may stack. LightX2V turbo never. Hybrid needs High-Memory opt-in."""
    hybrid = is_turbo_hybrid_unet(unet)
    if combat == "off":
        return False, "combat LoRA skipped (off)"
    if combat == "on":
        if not high_mem:
            return False, "combat LoRA skipped (High-Memory only; this runtime is not)"
        return True, "combat LoRA on (High-Memory)"
    if hybrid:
        return False, "combat LoRA skipped (never with LightX2V turbo or TURBO-hybrid UNet)"
    return True, ""


def episode_voice(ep: dict[str, Any]) -> str:
    """Spoken audio lock. erotic lane defaults to japanese: H3 otherwise invents English."""
    raw = str((ep.get("render") or {}).get("voice") or "").strip().lower()
    if raw == "off":
        return ""
    if raw == "japanese" or episode_lane(ep) == "erotic":
        return "japanese"
    return ""


def episode_checkpoint(ep: dict[str, Any]) -> str:
    raw = str((ep.get("render") or {}).get("checkpoint") or "stock").strip().lower()
    return raw if raw in CHECKPOINTS else "stock"


def erotic_checkpoint_path(models_root: Path | str, spec: dict[str, Any]) -> Path:
    return Path(models_root) / EROTIC_MODELS_SUBDIR / str(spec["file"])


_WALK_SKIP_DIRS = frozenset(
    {
        "episodes",
        "inbox",
        "queued",
        "running",
        "done",
        "failed",
        "output",
        "input",
        "raw",
        "stills",
        "hud",
        "final",
        "logs",
        "loras",
        "vae",
        "text_encoders",
        "clip",
        "clip_vision",
        "__pycache__",
        "node_modules",
    }
)
_CACHE_WALK_DIRS = frozenset({"hub", "snapshots", "blobs", "refs", "fl2va", "models"})
_WEIGHT_SKIP_SUFFIXES = (".tmp", ".crdownload", ".aria2", ".json", ".txt", ".md", ".lock", ".jpg", ".png", ".mp4")


def _checkpoint_ready(path: Path, min_bytes: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= min_bytes
    except OSError:
        return False


def is_erotic_weight_path(path: Path | str) -> bool:
    """True for Eros Max files, including HuggingFace hub paths that only bake the id into the folder."""
    p = Path(path)
    name = p.name
    if name.endswith(".part"):
        name = name[: -len(".part")]
    hay = p.as_posix().replace("\\", "/")
    if hay.endswith(".part"):
        hay = hay[: -len(".part")]
    return is_erotic_unet_name(name) or is_erotic_unet_name(hay)


def _erotic_search_plan(models_root: Path) -> list[tuple[Path, int, bool]]:
    """(folder, extra_depth, cache_filter). Unit tests pass a tmp root not named models, so Drive/HF are skipped."""
    plan: list[tuple[Path, int, bool]] = [
        (models_root / EROTIC_MODELS_SUBDIR, 1, False),
        (models_root / "diffusion_models", 1, False),
        (models_root / "checkpoints", 1, False),
        (models_root / "unet", 1, False),
        (models_root, 1, False),
    ]
    if models_root.name != "models":
        return plan
    drive = models_root.parent
    plan.extend(
        [
            (drive, 1, False),
            (drive / "cache" / "hf", 6, True),
            (drive / "cache" / "huggingface", 6, True),
            (drive / "cache" / "hf" / "hub", 6, True),
        ]
    )
    posix = models_root.as_posix().replace("\\", "/").lower()
    if "/drive/" in posix or posix.startswith("/content/drive/"):
        md = Path("/content/drive/MyDrive")
        plan.extend(
            [
                (md, 0, False),
                (md / "Downloads", 2, False),
                (md / "models", 2, False),
                (md / "ComfyUI" / "models", 3, False),
            ]
        )
        try:
            if md.is_dir():
                for path in md.iterdir():
                    if not path.is_dir() or path.is_symlink() or path.name.startswith("."):
                        continue
                    if is_erotic_unet_name(path.name) or "eros" in path.name.lower():
                        plan.append((path, 4, False))
        except OSError:
            pass
    comfy = Path(os.environ.get("H3_COMFY_DIR") or COMFY_DIR_DEFAULT)
    plan.extend(
        [
            (comfy / "models" / "diffusion_models", 1, False),
            (comfy / "models" / "diffusion_models.local_bak", 1, False),
            (comfy / "models", 2, False),
        ]
    )
    return plan


def _walk_weight_files(
    folder: Path,
    *,
    depth: int,
    cache_filter: bool = False,
    inside_eros: bool = False,
) -> list[Path]:
    out: list[Path] = []
    if depth < 0:
        return out
    try:
        if not folder.is_dir() or folder.is_symlink():
            return out
        entries = list(folder.iterdir())
    except OSError:
        return out
    for path in entries:
        name = path.name
        if name.startswith("."):
            continue
        try:
            if path.is_dir():
                if path.is_symlink() or depth <= 0:
                    continue
                low = name.lower()
                if low in _WALK_SKIP_DIRS:
                    continue
                eros_dir = is_erotic_unet_name(name) or "eros" in low
                if cache_filter and not inside_eros and low not in _CACHE_WALK_DIRS and not eros_dir:
                    continue
                out.extend(
                    _walk_weight_files(
                        path,
                        depth=depth - 1,
                        cache_filter=cache_filter,
                        inside_eros=inside_eros or eros_dir,
                    )
                )
            elif path.is_file():
                out.append(path)
        except OSError:
            continue
    return out


def _best_erotic_weight(paths: list[Path], want: str, spec: dict[str, Any]) -> Path:
    expected = int(spec.get("expected_bytes") or 0)
    uniq: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        uniq.append(path)

    def rank(path: Path) -> tuple[int, int, int]:
        name = path.name[: -len(".part")] if path.name.endswith(".part") else path.name
        exact = 0 if name == want else 1
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        delta = abs(size - expected) if expected else 0
        return (exact, delta, -size)

    return sorted(uniq, key=rank)[0]


def is_turbo_hybrid_unet(name: str) -> bool:
    """True when turbo is already baked in. Eros Max fuses the 8-step turbo the way TURBO-hybrid did."""
    low = str(name or "").lower()
    if "turbo-hybrid" in low or "turbo_hybrid" in low:
        return True
    compact = low.replace("_", "").replace("-", "").replace(" ", "")
    return "erosmax" in compact


def eros_v1_uses_lcm(name: str) -> bool:
    """v1.0 8-step turbo publishes LCM. Older Eros Max names keep the preset sampler."""
    compact = str(name or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    return "erosmax" in compact and "8stepturbo" in compact


def locate_erotic_checkpoint(models_root: Path | str, spec: dict[str, Any] | None = None) -> Path | None:
    """Find a ready Eros Max on Drive / HF cache / Comfy. Incomplete copies under min_bytes are ignored."""
    spec = spec or CHECKPOINTS["eros-max"]
    min_bytes = int(spec.get("min_bytes") or 15_000_000_000)
    want = str(spec.get("file") or EROS_MAX_UNET)
    aliases = tuple(spec.get("aliases") or (want,))
    candidates: list[Path] = []
    explicit = (os.environ.get("H3_EROS_MAX") or "").strip()
    if explicit:
        extra = Path(explicit)
        if extra.is_file():
            candidates.append(extra)
        elif extra.is_dir():
            candidates.extend(_walk_weight_files(extra, depth=4, cache_filter=False))
    for folder, depth, cache_filter in _erotic_search_plan(Path(models_root)):
        for alias in aliases:
            exact = folder / alias
            if exact.is_file() or exact.is_symlink():
                candidates.append(exact)
            part = exact.with_name(exact.name + ".part")
            if part.is_file():
                candidates.append(part)
        candidates.extend(_walk_weight_files(folder, depth=depth, cache_filter=cache_filter))
    ready: list[Path] = []
    parts: list[Path] = []
    for path in candidates:
        name = path.name
        low = name.lower()
        if any(low.endswith(suf) for suf in _WEIGHT_SKIP_SUFFIXES):
            continue
        if not is_erotic_weight_path(path) and name != want and name != want + ".part" and name not in aliases and name not in {a + ".part" for a in aliases}:
            continue
        if not _checkpoint_ready(path, min_bytes):
            continue
        if name.endswith(".part"):
            parts.append(path)
        else:
            ready.append(path)
    if ready:
        return _best_erotic_weight(ready, want, spec)
    if parts:
        return _best_erotic_weight(parts, want, spec)
    return None


def _adopt_erotic_checkpoint(src: Path, dest: Path, min_bytes: int) -> Path:
    """Point models/erotic/<canonical> at a Drive copy. Never copy 22GB."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        src_r = src.resolve()
    except OSError:
        src_r = src
    if dest.exists() or dest.is_symlink():
        try:
            if dest.resolve() == src_r:
                return dest
        except OSError:
            pass
        dest_size = 0
        try:
            dest_size = dest.stat().st_size if dest.is_file() else 0
        except OSError:
            dest_size = 0
        if dest.is_file() and not dest.is_symlink() and dest_size >= min_bytes:
            return dest
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
    canonical_part = dest.with_name(dest.name + ".part")
    try:
        same_part = src_r == canonical_part.resolve() if canonical_part.exists() else False
    except OSError:
        same_part = False
    if src.name == dest.name + ".part" and src.parent == dest.parent or same_part:
        src.replace(dest)
        return dest
    try:
        dest.symlink_to(src_r)
        return dest
    except OSError as e:
        print("eros symlink failed", dest, "->", src_r, e)
        return src


def _checkpoint_errors(ep: dict[str, Any]) -> list[str]:
    """Stock slugs cannot load Eros Max. *-adult slugs must declare the erotic lane."""
    errs: list[str] = []
    render = ep.get("render") or {}
    slug = str(ep.get("slug") or "")
    lane_raw = str(render.get("lane") or "stock").strip().lower()
    ckpt_raw = str(render.get("checkpoint") or "stock").strip().lower()
    if lane_raw not in LANES:
        errs.append(f"render.lane must be one of {list(LANES)}")
    if ckpt_raw not in CHECKPOINTS:
        errs.append(f"render.checkpoint must be one of {list(CHECKPOINTS)}")
        return errs
    spec = CHECKPOINTS[ckpt_raw]
    if spec["erotic"] and lane_raw != "erotic":
        errs.append("render.checkpoint eros-max is erotic-only; set render.lane erotic")
    if slug in STOCK_ONLY_SLUGS and lane_raw == "erotic":
        errs.append(f"{slug} is a stock episode; render.lane erotic is forbidden")
    if slug in STOCK_ONLY_SLUGS and spec["erotic"]:
        errs.append(f"{slug} is a stock episode; render.checkpoint eros-max is forbidden")
    if slug.endswith(EROTIC_SLUG_SUFFIX) and lane_raw != "erotic":
        errs.append(f"{slug} must set render.lane erotic (stock UNet is not implied by the slug)")
    if slug.endswith(EROTIC_SLUG_SUFFIX) and not spec.get("erotic"):
        errs.append(f"{slug} must set an erotic checkpoint (eros-max or dasiwa)")
    return errs


def beat_source(beat: dict[str, Any]) -> str:
    return str(beat.get("source") or "still")


def is_ui_beat(beat: dict[str, Any]) -> bool:
    return beat_source(beat) == "ui"


def beat_still_as(beat: dict[str, Any]) -> str:
    """Where the authored still sits: opening frame (default), landing frame, or both."""
    raw = str(beat.get("still_as") or "first").strip() or "first"
    return raw


def uses_last_still(beat: dict[str, Any]) -> bool:
    return bool(beat.get("still")) and beat_still_as(beat) in ("last", "both")


def beat_renders(beat: dict[str, Any]) -> bool:
    """True when this beat can go to the GPU (a ui beat never does; a reuse beat only as fallback with a still)."""
    source = beat_source(beat)
    if source == "ui":
        return False
    if source == "still":
        return bool(beat.get("still"))
    return True


def episode_camera_pack(ep: dict[str, Any], override: str | None = None) -> str:
    """Pack name for this run. T2V episodes default to side2d so each clip can change camera."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("camera_pack") or "").strip()
    if raw:
        return canonical_camera(raw)
    if any(isinstance(b, dict) and beat_source(b) == "t2v" for b in (ep.get("beats") or [])):
        return DEFAULT_CAMERA_PACK
    return ""


def episode_connect(ep: dict[str, Any], override: str | None = None) -> str:
    """t2v / chain / landing. Empty keeps authored source/still_as."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("connect") or "").strip()
    if not raw:
        return ""
    return canonical_connect(raw)


def episode_end_connect(ep: dict[str, Any], override: str | None = None) -> str:
    """t2v / chain / follow. Empty keeps the recommended vanish cut."""
    raw = str(override if override not in (None, "") else (ep.get("render") or {}).get("end_connect") or "").strip()
    if not raw:
        return ""
    name = canonical_end_connect(raw)
    if name not in END_CONNECT_MODES:
        raise EpisodeError(f"render.end_connect must be one of {list(END_CONNECT_MODES)}")
    return name


def connect_rotates_camera(ep: dict[str, Any], override: str | None = None) -> bool:
    name = episode_connect(ep, override)
    if not name:
        return True
    spec = CONNECT_MODES.get(name) or {}
    return bool(spec.get("rotate_camera", True))


def _slide_trim_to_last(beat: dict[str, Any], clip_s: float) -> None:
    """Landing stills sit on the last generated frame; the shown window must include it."""
    trim = beat.get("trim")
    if not isinstance(trim, dict):
        seconds = min(5.0, float(clip_s))
        beat["trim"] = {"start": round(max(0.0, clip_s - seconds), 3), "seconds": seconds}
        return
    start = float(trim.get("start") or 0.0)
    seconds = float(trim.get("seconds") or 0.0) or float(clip_s)
    if start + seconds >= float(clip_s) - 0.05:
        return
    seconds = min(max(seconds, MIN_TRIM_S), float(clip_s))
    beat["trim"] = {"start": round(max(0.0, float(clip_s) - seconds), 3), "seconds": seconds}


def _toilet_chain_authored(beat: dict[str, Any]) -> bool:
    """Finger and squat acts are I2V. A t2v dropdown must not turn ThumbInButt back into T2V."""
    if str(beat.get("connect") or "").strip().lower() != "chain":
        return False
    return str(beat.get("id") or "").startswith("04-toilet")


def _connect_lock_holds(ep: dict[str, Any], beat: dict[str, Any], mode: str) -> bool:
    """Authored t2v/cut/off force T2V. Hospital chain/landing lets the dropdown win over t2v and cut."""
    locked = str(beat.get("connect") or "").strip().lower()
    if locked not in CONNECT_LOCKS:
        return False
    if (
        locked in ("t2v", "cut")
        and mode in ("chain", "landing")
        and str(ep.get("slug") or "") in DROPDOWN_WINS_T2V_LOCK
    ):
        return False
    return True


def apply_connect_mode(ep: dict[str, Any], override: str | None = None) -> dict[str, Any]:
    """Rewrite GPU beat source/still_as for a connect mode. UI and reuse beats stay put.

    t2v: every GPU beat is T2V including the first (prompt-correctable, cameras may change).
    chain: first GPU beat is T2V; later I2V from the previous clip's last frame.
    landing: first GPU still, later I2V onto the authored still as Picture 2.
    Hospital connect:t2v and connect:cut yield to chain and landing, so 前の最終フレームから続ける makes those shots I2V. off stays T2V. A new person outside a -spot beat is still T2V. Spot beats stay I2V.
    Rei's meeting hug (06-doggy-spot) stays a cut on chain and landing. The walk before it stays I2V.
    Toilet beats authored connect:chain stay I2V even when the dropdown is a cut.
    Non-gin rib ride seats and peaks authored connect:chain stay I2V even when the dropdown is a cut.
    The horn seat kiss authored connect:chain stays I2V even when the dropdown is a cut.
    Gin's jupo, mouth, seat, and peak authored connect:chain stay I2V even when the dropdown is a cut.
    """
    name = episode_connect(ep, override)
    if not name:
        return ep
    if name not in CONNECT_MODES:
        raise EpisodeError(f"render.connect must be one of {list(CONNECT_MODES)} (add a mode in h3_episode_packs.py)")
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    render["connect"] = name
    out["render"] = render
    gpu_seen = 0
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat):
            continue
        if beat.get("reuse"):
            gpu_seen += 1
            continue
        if (
            _toilet_chain_authored(beat)
            or _rib_ride_chain_authored(beat)
            or _tsuno_ride_kiss_chain_authored(beat)
            or _tsuno_bed_chain_authored(beat)
            or _gin_supine_chain_authored(beat)
            or _rib_wait_chain_authored(beat)
        ):
            beat["source"] = "chain"
            beat.pop("still_as", None)
            gpu_seen += 1
            continue
        if _connect_lock_holds(out, beat, name):
            beat["source"] = "t2v"
            beat.pop("still_as", None)
            gpu_seen += 1
            continue
        if name in ("chain", "landing") and _rei_front_hug_i2v_cut(beat):
            beat["source"] = "t2v"
            beat.pop("still_as", None)
            gpu_seen += 1
            continue
        if name == "t2v":
            beat["source"] = "t2v"
            beat.pop("still_as", None)
        elif name == "chain":
            if gpu_seen == 0:
                beat["source"] = "t2v"
                beat.pop("still_as", None)
            else:
                beat["source"] = "chain"
                beat.pop("still_as", None)
        else:  # landing
            if gpu_seen == 0:
                if beat.get("still"):
                    beat["source"] = "still"
                    beat["still_as"] = "first"
                else:
                    beat["source"] = "t2v"
                    beat.pop("still_as", None)
            elif beat.get("still"):
                beat["source"] = "still"
                beat["still_as"] = "last"
                _slide_trim_to_last(beat, beat_clip_seconds(out, beat))
            else:
                beat["source"] = "chain"
                beat.pop("still_as", None)
        gpu_seen += 1
    return out


def _has_combat_overlays(ep: dict[str, Any]) -> bool:
    return any(isinstance(b, dict) and isinstance(b.get(COMBAT_ROUTE_KEY), dict) for b in (ep.get("beats") or []))


def _has_story_overlays(ep: dict[str, Any]) -> bool:
    return any(
        isinstance(b, dict) and any(_is_overlay_payload(b.get(key)) for key in STORY_ROUTE_KEYS)
        for b in (ep.get("beats") or [])
    )


def _is_overlay_payload(value: Any) -> bool:
    if isinstance(value, dict):
        return True
    return isinstance(value, list) and any(isinstance(item, dict) for item in value)


def _expand_overlay(body: dict[str, Any], chosen: Any) -> list[dict[str, Any]]:
    """Dict overlay merges into one beat. List overlay replaces that beat with many."""
    if isinstance(chosen, list):
        out: list[dict[str, Any]] = []
        for item in chosen:
            if isinstance(item, dict):
                out.append(_merge_route_overlay(body, item))
        return out or [body]
    if isinstance(chosen, dict):
        return [_merge_route_overlay(body, chosen)]
    return [body]


def _honor_beat_connect(ep: dict[str, Any]) -> dict[str, Any]:
    """Authored t2v/cut/off stay T2V. Hospital chain/landing leaves t2v and cut locks to the dropdown."""
    mode = episode_connect(ep)
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat):
            continue
        if _connect_lock_holds(ep, beat, mode):
            beat["source"] = "t2v"
            beat.pop("still_as", None)
    return ep


def is_end_connect_beat(beat: dict[str, Any]) -> bool:
    return str(beat.get("connect") or "").strip().lower() == BEAT_CONNECT_END


def _wire_runtime_connect(beat: dict[str, Any], *, chain: bool) -> None:
    if beat.get("reuse") or is_ui_beat(beat):
        return
    if _rei_front_hug_i2v_cut(beat):
        beat["source"] = "t2v"
        beat.pop("still_as", None)
        return
    beat["source"] = "chain" if chain else "t2v"
    beat.pop("still_as", None)


def apply_end_connect(ep: dict[str, Any], *, end_connect: str | None = None) -> dict[str, Any]:
    """Wire scene-end walks (connect: end) from the runtime dropdown.

    t2v: vanish cut, next scene independent (recommended).
    chain: I2V the walk and the following non-ui beat from the previous last frame.
    follow: leave whatever 1番 already wired.
    """
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    if end_connect not in (None, ""):
        render["end_connect"] = canonical_end_connect(end_connect) or end_connect
        out["render"] = render
    key = episode_end_connect(out) or "t2v"
    if key not in END_CONNECT_MODES:
        raise EpisodeError(f"render.end_connect must be one of {list(END_CONNECT_MODES)}")
    render = dict(out.get("render") or {})
    render["end_connect"] = key
    out["render"] = render
    if key == "follow":
        return out
    beats = list(out.get("beats") or [])
    chain = key == "chain"
    gpu_seen = 0
    follow_next = False
    wired: list[Any] = []
    for beat in beats:
        if not isinstance(beat, dict):
            wired.append(beat)
            continue
        item = dict(beat)
        if is_ui_beat(item):
            wired.append(item)
            continue
        if follow_next:
            if not item.get("reuse"):
                _wire_runtime_connect(item, chain=True)
            follow_next = False
            gpu_seen += 1
            wired.append(item)
            continue
        if is_end_connect_beat(item):
            _wire_runtime_connect(item, chain=bool(chain and gpu_seen))
            follow_next = bool(chain)
            gpu_seen += 1
            wired.append(item)
            continue
        gpu_seen += 1
        wired.append(item)
    out["beats"] = wired
    return out


def _cast_english_names(ep: dict[str, Any], ids: list[str]) -> str:
    cast = ep.get("cast") or {}
    names: list[str] = []
    for cid in ids:
        row = cast.get(cid) or {}
        names.append(str(row.get("name_en") or cid).strip() or cid)
    if not names:
        return "The previous partner"
    if len(names) == 1:
        return names[0] if names[0].lower().startswith("the ") else "The " + names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def keep_chain_cast(ep: dict[str, Any]) -> dict[str, Any]:
    """I2V starts on the previous last frame. A missing body cannot be invented;
    an extra body cannot be deleted by saying 'only X in frame'.

    Grow (new person): T2V, so the newcomer is actually generated.
    A -spot encounter stays chain: the newcomer walks into the previous frame.
    Shrink (someone left): keep them in this beat's cast, fade them in the
    action, and KEEP the chain so 05→06 is a fade instead of a jump.
    Grow and shrink together: T2V, except a -spot, which stays chain
    and does not keep the previous extra person.
    """
    out = copy.deepcopy(ep)
    prev: set[str] = set()
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat) or not beat_renders(beat):
            beats.append(beat)
            continue
        item = dict(beat)
        intended = [str(c) for c in (item.get("cast") or [])]
        intended_set = set(intended)
        dropped = prev - intended_set
        added = intended_set - prev
        if beat_source(item) == "chain" and not item.get("reuse"):
            spot = str(item.get("id") or "").endswith("-spot")
            if spot:
                item.pop("fade_cast", None)
            elif added:
                item["source"] = "t2v"
                item.pop("still_as", None)
                item.pop("fade_cast", None)
            elif dropped:
                fade_ids = sorted(dropped)
                item["fade_cast"] = fade_ids
                item["cast"] = list(dict.fromkeys(intended + fade_ids))
                action = str(item.get("action") or "").strip()
                fade = (
                    f"{_cast_english_names(out, fade_ids)} "
                    f"{'dissolves' if len(fade_ids) == 1 else 'dissolve'} out through the far end of the corridor "
                    "during the first two seconds. From the third second the frame holds the adults who remain in this shot. "
                )
                action = GONE_FROM_FRAME_RE.sub("", action)
                action = FADE_ONLY_AYA_RE.sub("", action)
                action = FADE_NOBODY_ELSE_RE.sub("", action)
                if "fade out of frame" not in action.lower():
                    item["action"] = (fade + action).strip()
                else:
                    item["action"] = action.strip()
        prev = intended_set
        beats.append(item)
    out["beats"] = beats
    return out


def _look_clause(base: str, full: str) -> str:
    """The extra text a saved look adds after the base lock."""
    base_s = str(base or "").strip()
    full_s = str(full or "").strip()
    if base_s and full_s.startswith(base_s):
        return full_s[len(base_s):].strip().lstrip(",").strip()
    return full_s


def apply_look_triggers(ep: dict[str, Any]) -> dict[str, Any]:
    """After a named beat, later cuts load a saved cast look.

    The trigger beat itself keeps the base lock. A route that never plays
    that beat keeps the base lock. The shared cast.lock is not rewritten.
    A beat that already has its own cast_lock keeps that text and gains the
    extra clause when it is missing.
    """
    raw = ep.get("look_triggers") or []
    if not raw:
        return ep
    out = copy.deepcopy(ep)
    cast = out.get("cast") or {}
    specs: list[tuple[str, str, str, str]] = []
    for trig in raw:
        if not isinstance(trig, dict):
            continue
        who = str(trig.get("who") or "")
        look_name = str(trig.get("look") or "")
        after = str(trig.get("after") or "")
        row = cast.get(who) if isinstance(cast.get(who), dict) else {}
        looks = row.get("looks") if isinstance(row.get("looks"), dict) else {}
        full = str(looks.get(look_name) or "").strip()
        if not who or not after or not full:
            continue
        specs.append((after, who, full, _look_clause(str(row.get("lock") or ""), full)))
    if not specs:
        return out
    armed: dict[str, tuple[str, str]] = {}
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        item = dict(beat)
        shown = [str(c) for c in (item.get("cast") or [])]
        if armed and shown:
            locks = dict(item["cast_lock"]) if isinstance(item.get("cast_lock"), dict) else {}
            changed = False
            for who in shown:
                packed = armed.get(who)
                if not packed:
                    continue
                full, clause = packed
                existing = str(locks.get(who) or "").strip()
                if not existing:
                    locks[who] = full
                    changed = True
                elif clause and clause not in existing:
                    locks[who] = existing.rstrip(".").rstrip() + ", " + clause
                    changed = True
            if changed:
                item["cast_lock"] = locks
        bid = str(item.get("id") or "")
        for after, who, full, clause in specs:
            if bid == after:
                armed[who] = (full, clause)
        beats.append(item)
    out["beats"] = beats
    return out


def _merge_route_overlay(beat: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Replace route fields. menu/hud deep-merge so the command window can retarget."""
    out = dict(beat)
    for key, value in overlay.items():
        if key in ("menu", "hud") and isinstance(value, dict) and isinstance(out.get(key), dict):
            merged = dict(out[key])
            merged.update(value)
            out[key] = merged
        else:
            out[key] = value
    return out


def _merge_combat_overlay(beat: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    return _merge_route_overlay(beat, overlay)


def apply_combat_route(ep: dict[str, Any], *, combat: str | None = None) -> dict[str, Any]:
    """One story per Combat switch. On = fight prompts. Off/empty = sex prompts, no fights.

    Beat JSON keeps the off-route as the body and optional combat_on overlays.
    This strips the overlay so GPU prompts never mix both plots.
    """
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    if combat not in (None, ""):
        render["combat"] = canonical_combat(combat) or combat
        out["render"] = render
    on = episode_combat(out) == "on"
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        body = dict(beat)
        overlay = body.pop(COMBAT_ROUTE_KEY, None)
        if on and isinstance(overlay, dict):
            body = _merge_combat_overlay(body, overlay)
        beats.append(body)
    out["beats"] = beats
    return out


def _apply_story_ending(ep: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Flip last-beat complete and cards.fail so Colab story choice can succeed or fail."""
    out = ep
    beats = [b for b in (out.get("beats") or []) if isinstance(b, dict)]
    if beats:
        last = dict(beats[-1])
        hud = dict(last.get("hud") or {})
        hud["complete"] = bool(spec.get("complete"))
        last["hud"] = hud
        for earlier in beats[:-1]:
            earlier_hud = earlier.get("hud")
            if isinstance(earlier_hud, dict) and earlier_hud.get("complete"):
                earlier_hud["complete"] = False
        beats[-1] = last
        all_beats = list(out.get("beats") or [])
        # Replace the last dict beat in the original list.
        for i in range(len(all_beats) - 1, -1, -1):
            if isinstance(all_beats[i], dict):
                all_beats[i] = last
                break
        out["beats"] = all_beats
    cards = dict(out.get("cards") or {})
    if spec.get("complete"):
        cards.pop("fail", None)
    else:
        fail = dict(cards.get("fail") or {})
        fail["text"] = str(fail.get("text") or "ミッション失敗")
        fail["reason"] = str(spec.get("fail_reason") or fail.get("reason") or "失敗")
        fail["seconds"] = float(fail.get("seconds") or 2.8)
        fail["image"] = str(fail.get("image") or "last-frame")
        cards["fail"] = fail
    out["cards"] = cards
    return out


def _rei_front_hug_i2v_cut(beat: dict[str, Any]) -> bool:
    """Rei's meeting stays its own shot when the dropdown is I2V.

    The walk before it keeps the previous frame. A chain would morph that walk into the hug.
    """
    return str(beat.get("id") or "") == "06-doggy-spot" and str(beat.get("encounter") or "") == "rei"


def _rei_front_hug_beat(body: dict[str, Any]) -> dict[str, Any]:
    """Rei's meeting. A front hug and a french kiss, then the act branch.

    connect:cut so an I2V dropdown does not continue the walk into this shot.
    """
    return {
        "id": "06-doggy-spot",
        "source": "t2v",
        "connect": "cut",
        "trim": {"start": 0, "seconds": 8.0},
        "cast": ["aya", "rei"],
        "encounter": "rei",
        "place": body.get("place") or "",
        "camera": (
            "PROFILE side-on. Floor runs LEFT to RIGHT. "
            "The camera sits at this wide full-body distance. "
            "Both adults full body including both feet. Both faces stay in frame. "
            "Rei comes in from the front and the mouths meet."
        ),
        "action": (
            "They start already on this same linoleum spot. Aya stands facing RIGHT, fully nude. "
            "Rei comes straight in from the front and HUGS Aya at once. "
            "Both of Rei's arms WRAP tight around Aya's back and SQUEEZE. "
            "Chests, bellies, and hips PRESS FLUSH. "
            "Both faces stay a bright open smile. "
            "Mouths meet in a deep wet french kiss. Tongues intertwine and lick around each other's lips. "
            "Then the mouths part. A saliva string stretches between the parting lips. "
            "Last frame: they stand face to face, lips apart, a saliva string between the mouths, both smiling, "
            "both full body including both feet. "
            "Brisk real-time. Consensual adult game beat"
        ),
        "voices": [{"who": "aya", "line": "んっ"}],
        "sfx": "a lip-contact kiss smack when the mouths meet, HVAC",
        "music": body.get("music") or "Bass holds",
        "hud": dict(body.get("hud") or {}),
        "loco": "planted",
        "extra_loras": [["kiss", 0.5]],
        "trigger": "",
    }


def apply_story_route(
    ep: dict[str, Any],
    *,
    story: str | None = None,
    scenes: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One future per Colab 構成, or per hospital encounter when シーンごと is set.

    Body = ○受け入れる. on_* overlays hold the other four.
    Episodes without on_* keys are unchanged (霞東の 4 番はそのまま).
    Fight stories (5番) pin every scene and render.combat so Combat LoRA is allowed on 06/10.
    """
    out = copy.deepcopy(ep)
    if not _has_story_overlays(out):
        return out
    render = dict(out.get("render") or {})
    if story not in (None, ""):
        render["story"] = canonical_story(story) or story
        out["render"] = render
    if scenes not in (None, ""):
        render["scenes"] = scenes_to_choices(episode_scenes(out, scenes))
        out["render"] = render
    key = episode_story(out) or "accept"
    spec = STORY_MODES.get(key) or STORY_MODES["accept"]
    stories = resolve_encounter_stories(out)
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        enc = str(beat.get("encounter") or "")
        local = stories.get(enc, key) if enc in HOSPITAL_ENCOUNTERS else key
        overlay_field = STORY_OVERLAY_KEYS.get(local)
        chosen = beat.get(overlay_field) if overlay_field else None
        body = _pop_overlay_keys(beat, STORY_ROUTE_KEYS)
        body.pop(COMBAT_ROUTE_KEY, None)
        if str(body.get("id") or "") == "06-doggy" and str(body.get("encounter") or "") == "rei":
            beats.append(_rei_front_hug_beat(body))
        beats.extend(_expand_overlay(body, chosen))
    out["beats"] = beats
    render = dict(out.get("render") or {})
    render["story"] = key
    render["combat"] = spec.get("combat") or "off"
    out["render"] = render
    return out


def _pop_overlay_keys(beat: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    out = dict(beat)
    for key in keys:
        out.pop(key, None)
    return out


_EMBRACE_SHAFT = {
    "miki": ("Miki", "24cm", "the same vivid purple as the hips not pale-tan flesh"),
    "rei": ("Rei", "24cm", "the same vivid purple as the hips not pale-tan flesh"),
    "kana": ("Kana", "20cm", "the same vivid purple as the hips not pale-tan flesh"),
    "shino": ("Shino", "35cm", "the same pale gray-white as the hips not pale-tan flesh"),
    "tsuno": ("Tsuno", "24cm", "an ashen-gray shaft that stays ashen gray not pale-tan flesh"),
}


def _embrace_beat(
    base: str,
    suffix: str,
    who: str,
    action: str,
    *,
    loras: list[Any],
    loco: str = "planted",
    trigger: str = "",
    voices: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    if suffix == "walk":
        camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. The corridor continues past the RIGHT edge. "
            "Aya full body including feet. Only Aya."
        )
    elif suffix in ("hold", "in", "peak"):
        camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. Full body. "
            "Aya's feet stay in the air beside the partner's hips and stay inside the frame. "
            "The partner's soles stay on the linoleum and stay inside the frame. "
            "Both faces stay in frame. Distance stays the same."
        )
    else:
        camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. The corridor continues past the RIGHT edge. "
            "Both adults full body including feet. Both faces stay in frame."
        )
    beat: dict[str, Any] = {
        "id": f"{base}-{suffix}",
        "source": "t2v",
        "connect": "end" if suffix == "walk" else "t2v",
        "trim": {"start": 0, "seconds": 8.0 if suffix == "walk" else 10.0},
        "cast": ["aya"] if suffix == "walk" else ["aya", who],
        "extra_loras": loras,
        "trigger": trigger,
        "camera": camera,
        "action": action,
        "voices": voices or [{"who": "aya", "line": "んっ"}],
        "sfx": "a lip-contact kiss smack when the mouths meet, HVAC" if suffix in ("hug", "hold", "peak", "walk") else "HVAC",
        "music": "Bass holds",
        "hud": {
            "mission": "出口に出る",
            "mission_keyword": "出口",
            "health": 0.9,
            "money": "¥0",
            "objective_bearing": 0,
            "complete": False,
            "hint": "□ 誘う",
            "stamina": 0.3,
            "heat": 4,
            "objective_distance": 0.3,
            "icons_active": [],
        },
    }
    if suffix == "walk":
        beat["loco"] = "walk"
    elif suffix in ("hold", "in", "peak"):
        beat["camera_pack"] = "none"
    else:
        beat["loco"] = loco
    return beat


def embrace_sequence(base: str, enc: str) -> list[dict[str, Any]]:
    """Spot stays. These beats are the next scenes. Dog, slime, anthro, and gin are not in this map."""
    name, cm, color = _EMBRACE_SHAFT[enc]
    who = enc
    shaft = f"the erect {cm} {color}"
    if enc == "tsuno":
        hug = (
            f"They start already on this same linoleum spot. {name} STANDS directly behind Aya, both facing RIGHT. "
            f"{name}'s breasts PRESS FLUSH into Aya's back with no gap. Both hands KNEAD Aya's breasts from behind. "
            f"One hand also STROKES {shaft} up and down while the bodies stay pressed flush. "
            f"Then Aya TURNS her whole body to face {name}. As she turns, both hands LEAVE the shaft. "
            "Mouths meet in a deep wet french kiss. Tongues intertwine. Both faces stay in frame. Full body including feet. "
            "Last frame: face to face, mouths joined, hands off the shaft. Brisk real-time. Consensual adult game beat"
        )
    else:
        hug = (
            f"They start already on this same linoleum spot. {name} STEPS toward Aya. "
            f"Both of {name}'s hands WRAP behind Aya's back. Chests, bellies, and hips PRESS FLUSH with no gap. "
            "Mouths meet in a deep wet french kiss. Tongues intertwine. Both faces stay in frame. Full body including feet. "
            "Last frame: arms around Aya's back, chests flush, mouths joined. Brisk real-time. Consensual adult game beat"
        )
    wall = (
        f"They start already face to face on this same linoleum spot, mouths just parted. "
        f"{name} PUSHES Aya until Aya's back is against the peeling wall. Aya smiles. "
        "One of Aya's legs lifts and the knee opens outward. The other foot stays planted on the linoleum. "
        f"{shaft} stays in front of the hips. Both faces stay in frame. Full body including feet. "
        "Last frame: Aya's back on the wall, one foot on the linoleum, one knee open, both smiling. "
        "Brisk real-time. Consensual adult game beat"
    )
    cunny = (
        f"They start already at the wall on this same linoleum spot. Aya's back stays on the wall. One foot stays on the linoleum. "
        f"{name} SQUATS in front of Aya. {name}'s mouth meets Aya's hairless pussy. The tongue licks. "
        "Both faces stay in frame. Full body including feet. "
        f"Last frame: {name} stands in front of Aya on both feet on the linoleum. Aya's back stays on the wall. "
        f"One of Aya's feet stays on the linoleum. The erect {cm} stays in front of the hips. "
        "Brisk real-time. Consensual adult game beat"
    )
    hold_joined = (
        "They start already at the wall on this same linoleum spot, face to face. "
        f"{name} already STANDS with both soles on the linoleum. "
        f"Both of {name}'s arms wrap under Aya's thighs. "
        "Both of Aya's knees stay up and open. "
        f"Both of Aya's feet stay in the air beside {name}'s hips. "
        f"Aya's arms WRAP behind {name}'s back. Chests press flush. Mouths stay joined. Tongues slide together. "
        "The hairless pussy hangs DIRECTLY in front of the glans. "
        f"Then the erect {cm} TRAVELS INTO the hairless pussy until the hips meet at the BASE. "
        "HOLD still joined at the BASE until the last frame. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, "
        "mouth open, thick saliva dripping from the open mouth, drowning in pleasure. "
        f"{name}'s face is the same pleasure-drunk happy smile, mouth open, thick saliva dripping. "
        "Last frame: both knees held up and open, "
        f"Aya's feet in the air beside {name}'s hips, {name}'s soles on the linoleum, "
        "hips flush, the shaft buried to the root, mouths joined. "
        "Both adults full body including the held feet."
    )
    hold_lift = (
        "They start already at the wall on this same linoleum spot, face to face, both soles on the linoleum. "
        f"{name} already STANDS with both soles on the linoleum. "
        f"Both of {name}'s arms go under Aya's thighs and LIFT until the feet leave the linoleum. "
        "Both of Aya's knees come up and open. "
        f"Both of Aya's feet leave the linoleum. Both of Aya's feet stay in the air beside {name}'s hips. "
        f"Aya's arms WRAP behind {name}'s back. Chests press flush. Mouths stay joined. Tongues slide together. "
        "The hairless pussy hangs DIRECTLY in front of the glans. The shaft stays outside. "
        "Last frame: both knees up and open, "
        f"Aya's feet in the air beside {name}'s hips, {name}'s soles on the linoleum, "
        "the shaft still outside, mouths joined. "
        "Both adults full body including the held feet."
    )
    hold_in = (
        "They start already lifted on this same linoleum spot. "
        f"Both of {name}'s arms stay under Aya's thighs. "
        "Both knees stay up and open. "
        f"Aya's feet stay in the air beside {name}'s hips. {name}'s soles stay on the linoleum. "
        f"Aya's arms stay wrapped behind {name}'s back. Mouths stay joined. Tongues slide together. "
        "The hairless pussy hangs DIRECTLY in front of the glans. "
        f"Then the erect {cm} TRAVELS INTO the hairless pussy in one continuous press until the hips meet at the BASE. "
        "HOLD still joined at the BASE until the last frame. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, "
        "mouth open, thick saliva dripping from the open mouth, drowning in pleasure. "
        f"{name}'s face is the same pleasure-drunk happy smile, mouth open, thick saliva dripping. "
        "Last frame: both knees held up and open, "
        f"Aya's feet in the air beside {name}'s hips, {name}'s soles on the linoleum, "
        "hips flush, the shaft at the BASE inside, buried to the root, mouths joined. "
        "Both adults full body including the held feet."
    )
    hold = hold_joined if enc == "tsuno" else hold_lift
    peak = (
        "They start already joined on this same linoleum spot. Both knees stay held up and open. "
        f"Aya's feet stay in the air beside {name}'s hips. {name}'s feet stay on the linoleum. "
        f"Aya's arms stay wrapped behind {name}'s back. Mouths stay joined. "
        f"The erect {cm} stays buried to the root. Short vertical moves keep the glans inside. "
        "HOLD still joined at the BASE until the last frame. "
        f"{name} finishes INSIDE Aya. A little thick WHITE goo leaks around the base and stays inside the pussy. "
        "Both climax. Mouths stay joined through the finish. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, "
        "mouth open, thick saliva dripping from the open mouth, drowning in pleasure. "
        f"{name}'s face is the same pleasure-drunk happy smile, mouth open, thick saliva dripping. "
        "Aya says 「あ、いく」. "
        "Last frame: orgasm faces, mouths joined, hips flush, the shaft still buried to the root, both knees held up. "
        "Brisk real-time. Consensual adult game beat"
    )
    walk = (
        "Strict timeline on this same linoleum spot. From 0 to 3 seconds they stay close, both smiling, "
        f"mouths joined, tongues intertwine, arms around each other's backs, thick saliva dripping, "
        f"and the shaft pulls out of Aya's pussy. A saliva string stretches between the parting lips. "
        f"From 3 to 5 seconds {name} steps out of the frame to the RIGHT and is gone. "
        "From 5 to 8 seconds only Aya WALKS RIGHT along the corridor, fully nude, female body. "
        "No penis. The grown shaft is gone. Only Aya is in the corridor. "
        "Ahead a T-junction fork: a corridor LEFT and a corridor RIGHT from Aya, a peeling wall dead ahead. "
        "Last frame: only Aya walking RIGHT, fully nude, female body. "
        "Brisk real-time. Consensual adult game beat"
    )
    kiss = [["kiss", 0.5], "mystic"]
    seq = [
        _embrace_beat(base, "hug", who, hug, loras=kiss),
        _embrace_beat(base, "wall", who, wall, loras=["mystic"]),
        _embrace_beat(
            base,
            "cunny",
            who,
            cunny,
            loras=[["cunny", 0.8], "mystic"],
            trigger="performing cunnilingus",
        ),
        _embrace_beat(
            base,
            "hold",
            who,
            hold,
            loras=[["kiss", 0.5], ["mystic", 0.5], ["penis", 0.45], ["synth", 0.4]],
        ),
    ]
    if enc != "tsuno":
        seq.append(
            _embrace_beat(
                base,
                "in",
                who,
                hold_in,
                loras=[["kiss", 0.5], ["mystic", 0.5], ["penis", 0.45], ["synth", 0.4]],
            )
        )
    seq.extend(
        [
            _embrace_beat(
                base,
                "peak",
                who,
                peak,
                loras=[["kiss", 0.5], ["mystic", 0.5], ["thrust", 0.55], ["aerith", 0.8]],
                trigger="",
                voices=[{"who": "aya", "line": "あ、いく"}],
            ),
            _embrace_beat(base, "walk", who, walk, loras=kiss),
        ]
    )
    return seq


def _apply_embrace_tsuno(ep: dict[str, Any]) -> dict[str, Any]:
    """When 誘う uses the embrace choice, the horn act after the spot uses the behind-hug sequence."""
    if (episode_invite_pose(ep) or "") != "embrace":
        return ep
    if (episode_story(ep) or "") != "invite":
        return ep
    if (episode_tsuno(ep) or "off") == "off":
        return ep
    beats: list[Any] = []
    swapped = False
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        bid = str(beat.get("id") or "")
        if bid == "04-tsuno-meet" and not swapped:
            beats.extend(embrace_sequence("04-tsuno", "tsuno"))
            swapped = True
            continue
        if swapped and bid in ("04-tsuno-in", "04-tsuno-peak", "04-tsuno-walk", "04-tsuno-meet"):
            continue
        beats.append(beat)
    ep = dict(ep)
    ep["beats"] = beats
    return ep


_AYA_RIB_FEET: dict[str, tuple[str, str]] = {
    "03-kiss": ("Miki", "24cm"),
    "06-doggy": ("Rei", "24cm"),
    "09-join": ("Kana", "20cm"),
    "12-exit": ("Shino", "35cm"),
    "04-tsuno": ("Tsuno", "ashen-gray 24cm"),
}
_RIB_BASE_OF: dict[str, str] = {
    "03-kiss-wait": "03-kiss",
    "03-kiss-ride": "03-kiss",
    "06-doggy-wait": "06-doggy",
    "06-doggy-ride": "06-doggy",
    "09-join-wait": "09-join",
    "09-join-ride": "09-join",
    "12-exit-wait": "12-exit",
    "12-exit-ride": "12-exit",
    "04-tsuno-wait": "04-tsuno",
    "04-tsuno-ride": "04-tsuno",
}


def _bent_aya_feet(base: str, kind: str) -> tuple[str, str]:
    """Pre-column seat. Knees stay bent. The shaft adult's hands rest on Aya's breasts."""
    partner, shaft = _AYA_RIB_FEET[base]
    if kind == "wait":
        camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including both feet. "
            f"{partner} stays on her back, head RIGHT, feet LEFT. The erect {shaft} stands straight UP. "
            "Aya stands over the hips, head LEFT. Both soles plant on the linoleum on either side of the ribs, "
            "one sole beside each side of the chest. Both knees stay bent. Hips stay over the groin. "
            "Weight stays on the soles. The hairless pussy hangs directly above the glans."
        )
        action = (
            "They start already on this same linoleum spot. "
            f"{partner} stays on her back, head RIGHT, feet LEFT, the erect {shaft} straight UP. "
            "Aya STANDS over the hips, head LEFT. "
            f"Both of Aya's soles plant on the linoleum on either side of {partner}'s ribs, "
            "one sole beside each side of the chest. Both knees stay bent. Hips stay over the groin. "
            "Weight stays on the soles. Aya's hairless pussy hangs DIRECTLY ABOVE the glans. "
            "Last frame: both soles beside the ribs, both knees bent, the pussy above the glans, the shaft still outside. "
            "Both adults full body including both feet."
        )
        return camera, action
    camera = (
        "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including both feet. Distance stays the same. "
        f"{partner} lies fully on her back, head on the RIGHT, feet pointing LEFT. "
        f"The erect {shaft} stands vertically straight UP from the groin. "
        f"Aya faces {partner}, head on the LEFT. "
        f"Both of Aya's soles plant on the linoleum on either side of {partner}'s ribs, "
        "one sole beside each side of the chest. Both knees stay bent. Hips stay over the groin. Weight stays on the soles."
    )
    action = (
        "They start already on this same linoleum spot. "
        f"{partner} already lies fully on her back, the back of her head on the linoleum, shoulders on the linoleum, "
        "head on the RIGHT, feet pointing LEFT. "
        f"The erect {shaft} is rooted in the groin and stands vertically straight UP. "
        f"Aya faces {partner}, head on the LEFT. "
        f"Both of Aya's soles plant on the linoleum on either side of {partner}'s ribs, "
        "one sole beside each side of the chest. Both knees stay bent. Hips stay over the groin. Weight stays on the soles. "
        "The hairless pussy hangs DIRECTLY ABOVE the glans. "
        f"Aya LOWERS her hips STRAIGHT DOWN once until the {shaft} TRAVELS INTO the pussy to the root and the buttocks meet the hips. "
        "HOLD still joined at the BASE until the last frame. "
        "Both of Aya's soles stay on the linoleum beside the ribs. "
        f"{partner}'s hands REST on Aya's breasts, one hand on each breast. "
        "The shaft stays buried to the root until the last frame. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, mouth open, "
        "thick saliva dripping from the open mouth, drowning in pleasure. "
        f"{partner}'s face is the same pleasure-drunk happy smile, mouth open, thick saliva dripping. "
        "Last frame: hips flush, the shaft buried to the root, both soles beside the ribs, both knees bent. "
        "Both adults full body including both feet."
    )
    return camera, action


def _column_aya_feet(base: str, kind: str) -> tuple[str, str]:
    """Narrow column, then one bend. Aya's hands land on the shaft adult's chest."""
    partner, shaft = _AYA_RIB_FEET[base]
    if kind == "wait":
        camera = (
            "PROFILE side-on. The camera holds this one frame. Floor runs LEFT to RIGHT. "
            "Both adults stay full body, both feet inside the frame. "
            f"{partner} stays on her back, head RIGHT, feet LEFT. The erect {shaft} stands straight UP. "
            "Aya is a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
            "Aya's legs drop straight down, close together, almost parallel. "
            f"Each sole plants on the linoleum immediately beside {partner}'s ribcage, "
            "one sole on the near side, one sole on the far side. "
            "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
            "Weight stays on both soles. Aya's hips stay above the ribs. The hairless pussy hangs directly above the glans."
        )
        action = (
            "They start already on this same linoleum spot. "
            f"{partner} stays on her back, head RIGHT, feet LEFT, the erect {shaft} straight UP. "
            "Aya RISES once from the kneel into a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
            "Aya's legs drop straight down, close together, almost parallel. "
            f"Each sole plants on the linoleum on either side of {partner}'s ribs, immediately beside the ribcage, "
            "one sole on the near side, one sole on the far side. "
            "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
            "Weight stays on both soles. Aya's hips stay above the ribs. "
            "Aya's hairless pussy hangs DIRECTLY ABOVE the glans. The shaft stays outside. "
            "She HOLDS that stand until the last frame. "
            "Last frame: Aya is a vertical column, legs straight and close, both soles on the linoleum beside the ribs, "
            "the near foot crossing in front of the belly, the pussy above the glans, the shaft still outside. "
            "Both adults full body including both feet."
        )
        return camera, action
    camera = (
        "PROFILE side-on. The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
        "Distance stays the same. "
        f"{partner} lies fully on her back, head on the RIGHT, feet pointing LEFT. "
        f"The erect {shaft} stands vertically straight UP from the groin. "
        "Aya already stands over the hips as a vertical column, head on the LEFT, face in profile looking RIGHT. "
        "Aya's legs drop straight down, close together, almost parallel. "
        f"Each sole plants on the linoleum immediately beside {partner}'s ribcage, "
        "one sole on the near side, one sole on the far side. "
        "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
        "Weight stays on both soles."
    )
    action = (
        "They start already on this same linoleum spot. "
        f"{partner} already lies fully on her back, the back of her head on the linoleum, shoulders on the linoleum, "
        "head on the RIGHT, feet pointing LEFT. "
        f"The erect {shaft} is rooted in the groin and stands vertically straight UP. "
        "Aya already stands over the hips, head on the LEFT, a vertical column, face in profile looking RIGHT. "
        "Aya's legs drop straight down, close together, almost parallel. "
        f"Each sole plants on the linoleum on either side of {partner}'s ribs, immediately beside the ribcage, "
        "one sole on the near side, one sole on the far side. "
        "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
        "Weight stays on both soles. Aya's hips stay above the ribs. "
        "The hairless pussy hangs DIRECTLY ABOVE the glans. The shaft stays outside. "
        f"THEN both knees bend. The torso leans toward {partner}. "
        f"Aya's hands land on {partner}'s chest, one hand on each side of the chest. "
        f"Aya LOWERS her hips STRAIGHT DOWN once until the {shaft} TRAVELS INTO the pussy to the root and the buttocks meet the hips. "
        "HOLD still joined at the BASE until the last frame. "
        "Both soles stay on the linoleum beside the ribs. The shaft stays buried to the root until the last frame. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, mouth open, "
        "thick saliva dripping from the open mouth, drowning in pleasure. "
        f"{partner}'s face is the same pleasure-drunk happy smile, mouth open, thick saliva dripping. "
        f"Last frame: both knees bent, torso leaned toward {partner}, Aya's hands on {partner}'s chest, hips flush, "
        "the shaft buried to the root, both soles beside the ribs. "
        "Both adults full body including both feet."
    )
    return camera, action


def _gin_column_feet(kind: str) -> tuple[str, str]:
    """Gin rides supine Aya. Column first, then Gin's hands on Aya's chest."""
    if kind == "wait":
        camera = (
            "PROFILE side-on. The camera holds this one frame. Floor runs LEFT to RIGHT. "
            "Both adults stay full body, both feet inside the frame. "
            "Aya stays on her back, head RIGHT, feet LEFT. The erect 24cm stands straight UP. "
            "Gin is a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
            "Gin's legs drop straight down, close together, almost parallel. "
            "Each sole plants on the linoleum immediately beside Aya's ribcage, one sole on the near side, one sole on the far side. "
            "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
            "Weight stays on both soles. Gin's hips stay above the ribs. The hairless pussy hangs directly above the glans."
        )
        action = (
            "They start already on this same linoleum spot. "
            "Aya stays on her back, head RIGHT, feet LEFT, the erect 24cm straight UP. "
            "Gin RISES once from the kneel into a vertical column over the hips, head LEFT, face in profile looking RIGHT. "
            "Gin's legs drop straight down, close together, almost parallel. "
            "Each sole plants on the linoleum on either side of Aya's ribs, immediately beside the ribcage, "
            "one sole on the near side, one sole on the far side. "
            "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
            "Weight stays on both soles. Gin's hips stay above the ribs. "
            "Gin's hairless pussy hangs DIRECTLY ABOVE the glans. The shaft stays outside. "
            "She HOLDS that stand until the last frame. "
            "Last frame: Gin is a vertical column, legs straight and close, both soles on the linoleum beside the ribs, "
            "the near foot crossing in front of the belly, the pussy above the glans, the shaft still outside. "
            "Both adults full body including both feet."
        )
        return camera, action
    camera = (
        "PROFILE side-on. The camera holds. Floor runs LEFT to RIGHT. Both adults stay full body, both feet inside the frame. "
        "Distance stays the same. Aya already lies fully on her back, head RIGHT, feet LEFT. "
        "The erect 24cm stands straight UP from the groin. "
        "Gin already stands over the hips as a vertical column, head LEFT, face in profile looking RIGHT. "
        "Gin's legs drop straight down, close together, almost parallel. "
        "Each sole plants on the linoleum immediately beside Aya's ribcage, one sole on the near side, one sole on the far side. "
        "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
        "Weight stays on both soles."
    )
    action = (
        "They start already on this same linoleum spot. "
        "Aya already lies fully on her back, the back of her head on the linoleum, shoulders on the linoleum, "
        "head on the RIGHT, feet pointing LEFT. "
        "The erect 24cm is rooted in the groin and stands vertically straight UP. "
        "Gin already stands over the hips, head on the LEFT, a vertical column, face in profile looking RIGHT. "
        "Gin's legs drop straight down, close together, almost parallel. "
        "Each sole plants on the linoleum on either side of Aya's ribs, immediately beside the ribcage, "
        "one sole on the near side, one sole on the far side. "
        "The ankles stay close. In this side view the near foot crosses in front of the belly. That sole stays on the linoleum. "
        "Weight stays on both soles. Gin's hips stay above the ribs. "
        "Gin's hairless pussy hangs DIRECTLY ABOVE the glans. The shaft stays outside. "
        "Then both knees bend. The torso leans toward Aya. "
        "Gin's hands land on Aya's chest, one hand on each side of the chest. "
        "Gin LOWERS her hips STRAIGHT DOWN once until the 24cm TRAVELS INTO Gin's pussy to the root and the buttocks meet the hips. "
        "HOLD still joined at the BASE until the last frame. "
        "Both soles stay on the linoleum beside the ribs. The shaft stays buried to the root until the last frame. "
        "Aya's face is a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, mouth open, "
        "thick saliva dripping from the open mouth, drowning in pleasure. Gin's lips stay closed. "
        "Last frame: both knees bent, torso leaned toward Aya, Gin's hands on Aya's chest, hips flush, "
        "the shaft buried to the root, both soles beside the ribs. "
        "Both adults full body including both feet."
    )
    return camera, action


def apply_ride_foot_style(ep: dict[str, Any]) -> dict[str, Any]:
    """Swap wait/ride feet after the overlay merge. Peaks stay joined with bent knees.

    Column JSON for the four partners stays as authored. Bent pose rewrites those four.
    Gin and the horn stay on their authored bent seat unless that mode asks for the column.
    """
    poses = resolve_encounter_poses(ep)
    stories = resolve_encounter_stories(ep)
    gin_key = episode_gin(ep) or "off"
    beats: list[Any] = []
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        bid = str(beat.get("id") or "")
        kind = "wait" if bid.endswith("-wait") else "ride" if bid.endswith("-ride") else ""
        base = _RIB_BASE_OF.get(bid, "")
        camera_action: tuple[str, str] | None = None
        if base in ("03-kiss", "06-doggy", "09-join", "12-exit") and kind:
            enc = str(beat.get("encounter") or "") or {
                "03-kiss": "miki",
                "06-doggy": "rei",
                "09-join": "kana",
                "12-exit": "shino",
            }[base]
            if stories.get(enc) == "invite" and poses.get(enc) == "ride_bent":
                camera_action = _bent_aya_feet(base, kind)
        elif bid in ("04-gin-wait", "04-gin-ride") and gin_key == "taken_column":
            camera_action = _gin_column_feet("wait" if bid.endswith("-wait") else "ride")
        if camera_action is None:
            beats.append(beat)
            continue
        item = dict(beat)
        item["camera"], item["action"] = camera_action
        beats.append(item)
    out = dict(ep)
    out["beats"] = beats
    return out


def _pin_ride_person(
    render: dict[str, Any],
    parsed: dict[str, tuple[str | None, str | None]],
    shown: dict[str, bool],
    who: str,
    style: str,
) -> None:
    pose = "ride_bent" if style == "bent" else "ride"
    if who in HOSPITAL_ENCOUNTERS:
        parsed[who] = ("invite", pose)
        shown[who] = True
        return
    if who == "gin":
        render["gin"] = "taken" if style == "bent" else "taken_column"
        return
    if who == "tsuno":
        render["tsuno"] = "invite_ride" if style == "bent" else "invite_ride_column"
        return
    raise EpisodeError(f"ride person {who}")


def _merge_ride_fork(render: dict[str, Any], *, bent: str | None, column: str | None) -> None:
    """Pin one person onto each ride foot. The same person on both lists keeps the column."""
    if bent in (None, "") and column in (None, ""):
        return
    try:
        bent_who = canonical_ride_person(bent or "")
        column_who = canonical_ride_person(column or "")
    except ValueError as exc:
        raise EpisodeError(str(exc)) from exc
    if bent_who and bent_who == column_who:
        bent_who = ""
    render["ride_bent"] = bent_who
    render["ride_column"] = column_who
    if not bent_who and not column_who:
        return
    parsed = parse_scenes(render.get("scenes"))
    shown = parse_appear(render.get("appear") if "appear" in render else None)
    if bent_who:
        _pin_ride_person(render, parsed, shown, bent_who, "bent")
    if column_who:
        _pin_ride_person(render, parsed, shown, column_who, "column")
    render["scenes"] = scenes_to_choices(parsed)
    render["appear"] = shown


def apply_invite_pose(ep: dict[str, Any], *, pose: str | None = None) -> dict[str, Any]:
    """Merge invite_pose_* overlays when that encounter is □誘う. Other stories just drop the keys."""
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    if pose not in (None, ""):
        render["invite_pose"] = canonical_invite_pose(pose) or pose
        out["render"] = render
    key = episode_invite_pose(out) or "all_fours"
    global_story = episode_story(out) or "accept"
    stories = resolve_encounter_stories(out)
    poses = resolve_encounter_poses(out)
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        enc = str(beat.get("encounter") or "")
        local_story = stories.get(enc, global_story) if enc in HOSPITAL_ENCOUNTERS else global_story
        local_pose = poses.get(enc, key) if enc in HOSPITAL_ENCOUNTERS else key
        field = INVITE_POSE_OVERLAY_KEYS.get(local_pose) if local_story == "invite" else None
        chosen = beat.get(field) if field else None
        has_invite_pose = any(key in beat for key in INVITE_POSE_ROUTE_KEYS)
        body = _pop_overlay_keys(beat, INVITE_POSE_ROUTE_KEYS)
        if (
            local_story == "invite"
            and local_pose == "embrace"
            and enc in _EMBRACE_SHAFT
            and enc != "tsuno"
            and has_invite_pose
        ):
            beats.extend(embrace_sequence(str(body.get("id") or enc), enc))
            continue
        beats.extend(_expand_overlay(body, chosen))
    out["beats"] = beats
    render = dict(out.get("render") or {})
    render["invite_pose"] = key
    out["render"] = render
    return out


def apply_toilet_route(ep: dict[str, Any], *, toilet: str | None = None) -> dict[str, Any]:
    """Replace the みき→れい walk with a toilet stall when Colab 7 is not 行かない."""
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    if toilet not in (None, ""):
        render["toilet"] = canonical_toilet(toilet) or toilet
        out["render"] = render
    key = episode_toilet(out) or "off"
    field = TOILET_OVERLAY_KEYS.get(key)
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        body = _pop_overlay_keys(beat, TOILET_ROUTE_KEYS)
        chosen = beat.get(field) if field else None
        if _is_overlay_payload(chosen):
            expanded = _expand_overlay(body, chosen)
            for item in expanded:
                item["encounter"] = "toilet"
                item.pop("on_invite", None)
            beats.extend(expanded)
        else:
            beats.append(body)
    out["beats"] = beats
    render = dict(out.get("render") or {})
    render["toilet"] = key
    out["render"] = render
    return out


def apply_optional_events(
    ep: dict[str, Any],
    *,
    gin: str | None = None,
    tsuno: str | None = None,
    dog: str | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Insert ward options after the toilet. Off drops that marker. Dog does not clear gin."""
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    if gin not in (None, ""):
        render["gin"] = canonical_gin(gin) or gin
        out["render"] = render
    if tsuno not in (None, ""):
        render["tsuno"] = canonical_tsuno(tsuno) or tsuno
        out["render"] = render
    if dog not in (None, ""):
        render["dog"] = canonical_dog(dog) or dog
        out["render"] = render
    if species not in (None, ""):
        render["species"] = canonical_species(species) or species
        out["render"] = render
    gin_key = episode_gin(out) or "off"
    tsuno_key = episode_tsuno(out) or "off"
    dog_key = episode_dog(out) or "off"
    species_key = episode_species(out) or "off"
    fields = {
        "gin": GIN_OVERLAY_KEYS.get(gin_key),
        "tsuno": TSUNO_OVERLAY_KEYS.get(tsuno_key),
        "dog": DOG_OVERLAY_KEYS.get(dog_key),
        "species": SPECIES_OVERLAY_KEYS.get(species_key),
    }
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        enc = str(beat.get("encounter") or "")
        if enc in fields:
            field = fields[enc]
            chosen = beat.get(field) if field else None
            body = _pop_overlay_keys(beat, _OPTIONAL_ROUTE_KEYS)
            if not _is_overlay_payload(chosen):
                continue
            beats.extend(_expand_overlay(body, chosen))
            continue
        beats.append(_pop_overlay_keys(beat, _OPTIONAL_ROUTE_KEYS))
    out["beats"] = beats
    render = dict(out.get("render") or {})
    render["gin"] = gin_key
    render["tsuno"] = tsuno_key
    render["dog"] = dog_key
    render["species"] = species_key
    out["render"] = render
    return out


# Invite lust finale. Only the last partner on an invite ending. Middle walks stay.
FINALE_LOOK: dict[str, str] = {
    "miki": (
        "Miki stays a slim adult with a short brown bob, vivid purple skin from face to the erect 24cm shaft, "
        "hollow empty dark eye sockets, open red lacerations and torn gashes across the face, neck, breasts, belly, back, "
        "arms, hands, thighs, knees, feet, hips, groin and the 24cm shaft, visible sweat beads on the intact purple skin "
        "between the open gashes, grimy dirty stains and wet peeling rotting patches on that skin, "
        "the 24cm shaft the same vivid purple as the hips not pale-tan flesh."
    ),
    "rei": (
        "Rei stays a slim feminine adult with long brown permed hair, vivid purple skin, vacant wide-open tired eyes, "
        "the LEFT half of her face and body stays readable as wet rotting raw red flesh on the left eye, left cheek, "
        "left breast, left arm and left hip, the right half stays vivid purple, thick extra-viscous dark-brown filthy "
        "sludge from hair to the erect 24cm shaft to her feet, open wounds across the torso, hips, groin and the 24cm shaft, "
        "the 24cm shaft the same vivid purple as the hips not pale-tan flesh."
    ),
    "kana": (
        "Kana stays a slim adult with long black hair, vivid purple skin, hollow empty dark eye sockets, visible fangs, "
        "dry scratch marks on the skin including the hips and the erect 20cm shaft, grimy dirty extra-viscous filthy slime "
        "covering her whole body including the 20cm shaft, wet peeling rotting patches on the shaft, "
        "the 20cm shaft the same vivid purple as the hips not pale-tan flesh."
    ),
    "shino": (
        "Shino stays an extremely tall elongated adult with long straight dark hair, very pale gray-white skin, "
        "vacant wide staring monster eyes, a long forked reptile tongue, long arms with hands past mid-thigh, "
        "grimy dirty stains from hair to the erect 35cm shaft to her feet, wet peeling rotting patches on the hips, "
        "groin and the 35cm shaft, the 35cm shaft the same pale gray-white as the hips not pale-tan flesh."
    ),
    "tsuno": (
        "Tsuno stays a slim feminine adult with long dark hair, ashen gray skin, a still-beautiful face whose LEFT half "
        "is cracked and decaying, one large single eye in the center of the face, two small dark horns at the hairline, "
        "each hand has exactly four long fingers, long decaying clawed feet, erect 24cm ashen-gray shaft with wet peeling "
        "rotting patches and grimy dirty stains on the hips, groin and the shaft, the shaft stays ashen gray not pale-tan flesh."
    ),
}
FINALE_NAME = {key: key[:1].upper() + key[1:] for key in FINALE_LOOK}
_FINALE_CLIMAX_OLD = (
    "Aya climaxes: wrecked pleasured orgasm face, body trembling with pleasure, drool dripping from the open mouth."
)
_FINALE_CLIMAX_NEW = (
    "Aya climaxes: wrecked pleasured orgasm face, eyes start to roll up until the whites show, "
    "tongue hanging out, thick saliva dripping, body trembling with pleasure."
)
_FINALE_FACE = (
    "Aya's tongue hangs out of her open mouth. Thick saliva drips from the tongue. "
    "Her face is ecstatic and lost in pleasure. "
)
_FINALE_PULL_RES = (
    re.compile(
        r" Then (?:Miki|Rei|Kana|Shino|Tsuno)'s hips PULL BACK so the shaft SLIDES OUT\. WHITE goo DRIPS DOWN\."
    ),
    re.compile(
        r" Then (?:Miki|Rei|Kana|Shino|Tsuno)'s hips draw back and the shaft leaves the anus\. The tip stays in the crack of the ass\."
    ),
    re.compile(
        r" They hold that join\. Then (?:Miki|Rei|Kana|Shino|Tsuno)'s hips draw back and the shaft leaves the (?:pussy|anus)\."
        r"(?: (?:Miki|Rei|Kana|Shino|Tsuno) lowers one of Aya's feet to the linoleum, then the other foot\."
        r" They remain standing still on this same linoleum mark\.)?"
    ),
)
_FINALE_LIMP = (
    " Aya ends flat on her back, fully limp, on this same linoleum spot. "
    "Her head rests on the linoleum. Her back rests on the linoleum. Her waist rests on the linoleum. "
    "Both knees lose their strength and fall outward. The inner thighs rest on the linoleum. "
    "The heels sit right beside the buttocks. The soles face each other. "
    "The legs stay open and spread on the linoleum. "
    "Her arms fall limp, one beside the head and one along her side. "
    "Her hands stay on the linoleum. Her legs rest on the linoleum with no hands on them. "
    "She stays still. Her chest rises with hard breaths."
)


def _finale_partner(beat: dict[str, Any]) -> str:
    for name in beat.get("cast") or []:
        key = str(name).strip().lower()
        if key in FINALE_LOOK:
            return key
    return ""


def _aya_was_filled(action: str) -> bool:
    low = action.lower()
    if "finishes inside gin" in low or "gin's pussy" in low:
        return False
    return any(
        phrase in low
        for phrase in (
            "finishes inside aya",
            "finishes inside the pussy",
            "finishes inside the anus",
            "fills the anus",
            "leaks around the base",
            "fills the pussy",
        )
    )


def _finale_pose(action: str) -> str:
    low = action.lower()
    if "held up" in low or ("forearms" in low and "anus" in low):
        return "nelson"
    if "wrap outside" in low or "astride the lap" in low:
        return "sit"
    if "sitting on" in low or "straddling" in low or "squat" in low:
        return "ride"
    if (
        "between the calves" in low
        or "palms stay on the grey wall" in low
        or "palms on the wall" in low
        or "palms planted on the wall" in low
    ):
        return "stand"
    if (
        "chest and cheek" in low
        or "between the open thighs" in low
        or "all fours" in low
        or "palms and knees" in low
    ):
        return "all_fours"
    return "m_open"


def _finale_anal(action: str) -> bool:
    low = action.lower()
    anal = "fills the anus" in low or "inside the anus" in low or "leaves the anus" in low
    vaginal = "fills the pussy" in low or "inside the pussy" in low or "leaks around the base" in low
    if anal and vaginal:
        return low.rfind("anus") > low.rfind("pussy")
    return anal


def _finale_drop_action(name: str, pose: str, anal: bool) -> str:
    who = FINALE_NAME[name]
    hole = "anus" if anal else "pussy"
    if pose == "all_fours":
        intro = (
            f"Already joined at the BASE on this same linoleum spot. Aya is on her palms and knees, the shaft inside the {hole}. "
            f"Her arms give out. Her chest DROPS onto the linoleum. She ROLLS onto her back. "
            f"The shaft SLIDES OUT as she rolls. {who} stays kneeling beside her."
        )
    elif pose == "ride":
        intro = (
            f"Aya is sitting on {who}'s hips on this same linoleum spot, shaft at the BASE inside the {hole}, torso leaned forward. "
            f"Her strength leaves the squat. She TIPS BACKWARD off the hips and FALLS onto her back on the linoleum beside {who}. "
            f"The shaft SLIDES OUT as she falls. {who} stays on her back."
        )
    elif pose == "stand":
        intro = (
            f"Aya stands with both palms on the wall on this same linoleum spot, hips pressed to {who}, the shaft at the BASE inside the {hole}. "
            f"Her knees buckle. She SLIDES down the wall and FALLS onto her back on the linoleum. "
            f"The shaft SLIDES OUT as she falls. {who} stoops beside her."
        )
    elif pose == "nelson":
        intro = (
            f"Aya is held up on this same linoleum spot, both thighs in {who}'s forearms, feet in the air, the shaft inside the {hole}. "
            f"Her body goes limp in {who}'s arms. {who} LOWERS Aya until her back meets the linoleum, then lets both thighs go. "
            f"The shaft SLIDES OUT as she is lowered. {who} stays beside her."
        )
    elif pose == "sit":
        intro = (
            f"{who} already sits on the linoleum, torso upright, both feet on the linoleum. "
            f"Aya faces {who}. Aya's thighs wrap outside {who}'s waist. Aya's calves lock behind {who}'s back. "
            f"Both of Aya's feet meet behind {who}, off the linoleum. The shaft stays at the BASE inside the {hole}. "
            f"Her strength leaves the lap. She tips backward until her back meets the linoleum. "
            f"The shaft SLIDES OUT as she tips. {who} stays beside her."
        )
    else:
        intro = (
            f"Already on her back on this same linoleum spot, knees pulled up, the shaft still at the BASE inside the {hole}. "
            f"Aya's strength leaves her. The knees FALL outward until the inner thighs meet the linoleum. "
            f"The heels slide down to sit beside the buttocks. The shaft SLIDES OUT as the hips go slack. "
            f"{who} stays kneeling beside her."
        )
    goo = f" Thick WHITE goo overflows from the {hole} and runs onto the linoleum."
    return (
        intro
        + _FINALE_LIMP
        + goo
        + " "
        + FINALE_LOOK[name]
        + " They do not cross the threshold. They stay in the building. "
        "Both stay fully nude. Brisk real-time. Consensual adult game beat"
    )


def _finale_kiss_action(name: str, pose: str, anal: bool) -> str:
    who = FINALE_NAME[name]
    hole = "anus" if anal else "pussy"
    if pose == "ride":
        approach = f"{who}'s torso COMES UP from the linoleum into a kneel beside Aya's head. "
    elif name == "shino":
        approach = "Shino is already stooping beside Aya's head so her head stays under the tubes. "
    else:
        approach = f"{who} is already beside Aya's head. "
    if name == "shino":
        tongue = (
            "Shino's long forked reptile tongue pushes into Aya's mouth and licks around the lips and the corners of the mouth. "
        )
    else:
        tongue = f"{who}'s tongue pushes into Aya's mouth and licks around the lips and the corners of the mouth. "
    return (
        "Aya is already flat on her back on this same linoleum spot, fully limp. "
        "Her head rests on the linoleum. Her back and her waist rest on the linoleum. "
        "Both knees are fallen outward. The inner thighs rest on the linoleum. "
        "The heels sit right beside the buttocks. The soles face each other. "
        "The legs stay open and spread on the linoleum. "
        "Her arms lie limp, one beside the head and one along her side. "
        "She stays still. Her chest rises with hard breaths. "
        f"Thick WHITE goo is on the {hole} and the linoleum. "
        + FINALE_LOOK[name]
        + " "
        + approach
        + f"{who}'s face LOWERS onto Aya's mouth. "
        "They stay joined in a deep wet french kiss, a tongue kiss. "
        + tongue
        + "Aya's tongue meets it, still hanging limp. "
        "They stay on this same linoleum spot. They do not cross the threshold. They stay in the building. "
        "Both stay fully nude. Last frame: mouths joined, the tongue still in Aya's mouth, Aya still flat and still. "
        "Brisk real-time. Consensual adult game beat"
    )


def _patch_finale_sex(beats: list[dict[str, Any]], peak_i: int) -> None:
    peak = beats[peak_i]
    action = str(peak.get("action") or "")
    if _FINALE_CLIMAX_OLD in action:
        action = action.replace(_FINALE_CLIMAX_OLD, _FINALE_CLIMAX_NEW, 1)
    for pattern in _FINALE_PULL_RES:
        action = pattern.sub("", action)
    partner = _finale_partner(peak)
    look = FINALE_LOOK.get(partner, "")
    if look and look not in action:
        action = action.replace("Both stay fully nude.", look + " Both stay fully nude.", 1)
    peak["action"] = action
    if peak_i <= 0:
        return
    hilt = beats[peak_i - 1]
    hilt_action = str(hilt.get("action") or "")
    low = hilt_action.lower()
    if "inside the mouth" in low or "tongue hangs out" in low or "last frame:" not in low:
        return
    if not any(phrase in low for phrase in ("shaft at the base inside", "shaft inside the pussy", "shaft inside the anus", "the shaft inside")):
        return
    hilt["action"] = hilt_action.replace("Last frame:", _FINALE_FACE + "Last frame:", 1)


def apply_invite_lust_finale(ep: dict[str, Any]) -> dict[str, Any]:
    """When an invite run ends, the last penetrator stays for the collapse and the kiss.

    Earlier invite scenes still walk on to the next adult. The partner's body, shaft,
    wounds and grime stay that person's, not the next name in the cast list.
    """
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ep
    if ending_story(ep) != "invite":
        return ep
    beats = [b for b in (ep.get("beats") or []) if isinstance(b, dict)]
    if not beats:
        return ep
    last = beats[-1]
    last_id = str(last.get("id") or "")
    if last_id.endswith("-kiss") or not last_id.endswith("-walk"):
        return ep
    peak_i = -1
    for i in range(len(beats) - 2, -1, -1):
        bid = str(beats[i].get("id") or "")
        if bid.endswith("-peak"):
            peak_i = i
            break
        if bid.endswith("-walk"):
            break
    if peak_i < 0 or not _aya_was_filled(str(beats[peak_i].get("action") or "")):
        return ep
    partner = _finale_partner(beats[peak_i])
    if not partner:
        return ep
    base = last_id[: -len("-walk")]
    ids = {str(b.get("id") or "") for b in beats}
    # Authored collapse and kiss already end this scene. Keep the goodbye walk.
    if f"{base}-drop" in ids and f"{base}-kiss" in ids:
        return ep
    action = str(beats[peak_i].get("action") or "")
    pose = _finale_pose(action)
    anal = _finale_anal(action) or pose == "nelson"
    _patch_finale_sex(beats, peak_i)
    hud = dict(last.get("hud") or {})
    hud["complete"] = False
    shared = {
        "source": "t2v",
        "connect": "t2v",
        "camera_pack": "none",
        "loco": "planted",
        "still": "",
        "trim": {"start": 0, "seconds": 8.0},
        "cast": ["aya", partner],
        "trigger": "",
        "encounter": last.get("encounter") or beats[peak_i].get("encounter") or partner,
        "place": beats[peak_i].get("place") or last.get("place") or "",
        "music": last.get("music") or "Bass holds",
        "hud": hud,
    }
    who = FINALE_NAME[partner]
    if pose == "sit":
        drop_camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including feet. "
            f"{who} sits on the linoleum. Aya faces {who}, thighs outside the waist, feet behind {who}, off the linoleum. "
            "Then Aya's back meets the linoleum. The camera holds."
        )
    else:
        drop_camera = (
            "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including feet. "
            f"Aya falling onto her back, then flat and limp with her legs spread, {who} beside her. The camera holds."
        )
    drop = {
        **shared,
        "id": f"{base}-drop",
        "extra_loras": [],
        "camera": drop_camera,
        "action": _finale_drop_action(partner, pose, anal),
        "voices": [{"who": "aya", "line": "はぁっ"}, {"who": partner, "line": "くっ"}],
        "sfx": "A body settling on linoleum, thick goo, HVAC",
    }
    kiss = {
        **shared,
        "id": f"{base}-kiss",
        "hud": dict(hud),
        "extra_loras": [["kiss", 0.5]],
        "camera": (
            "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including feet. "
            f"Aya flat on her back, limp, legs spread. {FINALE_NAME[partner]} beside her, tongue in Aya's mouth. The camera holds."
        ),
        "action": _finale_kiss_action(partner, pose, anal),
        "voices": [{"who": "aya", "line": "んっ"}, {"who": partner, "line": "んっ"}],
        "sfx": "A wet tongue kiss, HVAC",
    }
    ep["beats"] = beats[:-1] + [drop, kiss]
    return ep


def apply_appear_route(ep: dict[str, Any], *, appear: str | dict[str, Any] | None = None) -> dict[str, Any]:
    """Drop tagged encounters the Colab checkboxes turned off. Toilet beats stay if 7 is on."""
    out = copy.deepcopy(ep)
    shown = episode_appear(out, appear)
    tagged = any(isinstance(b, dict) and b.get("encounter") for b in (out.get("beats") or []))
    if not tagged:
        render = dict(out.get("render") or {})
        render["appear"] = shown
        out["render"] = render
        return out
    skipped = {name for name, on in shown.items() if not on}
    if tagged and not any(shown.get(name) for name in HOSPITAL_ENCOUNTERS):
        raise EpisodeError(APPEAR_NONE_MSG)
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        enc = str(beat.get("encounter") or "")
        if enc and enc not in OPTIONAL_ENCOUNTERS and enc in skipped:
            continue
        beats.append(beat)
    if not beats:
        raise EpisodeError(APPEAR_NONE_MSG)
    # Two ui beats in a row / ui first are invalid; drop a leading ui after a skip.
    cleaned: list[Any] = []
    for beat in beats:
        if not isinstance(beat, dict):
            cleaned.append(beat)
            continue
        if is_ui_beat(beat) and not cleaned:
            continue
        if is_ui_beat(beat) and cleaned and isinstance(cleaned[-1], dict) and is_ui_beat(cleaned[-1]):
            continue
        cleaned.append(beat)
    if not cleaned:
        raise EpisodeError("appear: at least one footage beat must stay")
    out["beats"] = cleaned
    render = dict(out.get("render") or {})
    render["appear"] = shown
    out["render"] = render
    out = apply_invite_lust_finale(out)
    spec = STORY_MODES.get(ending_story(out)) or STORY_MODES["accept"]
    return _apply_story_ending(out, spec)


def _has_rei_escape_overlays(ep: dict[str, Any]) -> bool:
    return any(
        isinstance(b, dict)
        and (
            str(b.get("rei_slot") or "").strip()
            or any(_is_overlay_payload(b.get(key)) for key in REI_ESCAPE_ROUTE_KEYS)
        )
        for b in (ep.get("beats") or [])
    )


def _inject_rei_filth(beat: dict[str, Any], filth: str | None) -> dict[str, Any]:
    if filth not in ("seat", "body"):
        return beat
    out = dict(beat)
    clause = REI_FILTH_BODY if filth == "body" else REI_FILTH_SEAT
    action = str(out.get("action") or "").strip()
    if clause not in action:
        out["action"] = (action + " " + clause).strip()
    hud = dict(out.get("hud") or {})
    hud["hint"] = REI_FILTH_HINT[filth]
    out["hud"] = hud
    return out


def apply_rei_escape_route(
    ep: dict[str, Any],
    *,
    mast: str | None = None,
    toilet: str | None = None,
    beast: str | None = None,
    moth: str | None = None,
    attack: str | None = None,
    kiss: str | None = None,
    oral: str | None = None,
    pose: str | None = None,
) -> dict[str, Any]:
    """Resolve futanari-rei-escape overlays. Episodes without rei_* keys are unchanged."""
    out = copy.deepcopy(ep)
    if not _has_rei_escape_overlays(out):
        return out
    render = dict(out.get("render") or {})
    if mast not in (None, ""):
        render["rei_mast"] = canonical_rei_mast(mast) or mast
    if toilet not in (None, ""):
        render["rei_toilet"] = canonical_rei_toilet(toilet) or toilet
    if beast not in (None, ""):
        render["rei_beast"] = canonical_rei_beast(beast) or beast
    if moth not in (None, ""):
        render["rei_moth"] = canonical_rei_moth(moth) or moth
    if attack not in (None, ""):
        render["rei_attack"] = canonical_rei_attack(attack) or attack
    if kiss not in (None, ""):
        render["rei_kiss"] = canonical_rei_kiss(kiss) or kiss
    if oral not in (None, ""):
        render["rei_oral"] = canonical_rei_oral(oral) or oral
    if pose not in (None, ""):
        render["rei_pose"] = canonical_rei_pose(pose) or pose
    out["render"] = render
    mast_key = episode_rei_mast(out) or "skip"
    toilet_key = episode_rei_toilet(out) or "ta"
    beast_key = episode_rei_beast(out) or "accept"
    moth_key = episode_rei_moth(out) or "tail"
    attack_key = episode_rei_attack(out) or "rei"
    kiss_key = episode_rei_kiss(out) or "off"
    oral_key = episode_rei_oral(out) or "skip"
    pose_key = episode_rei_pose(out) or "fours"
    if mast_key not in REI_MAST_MODES:
        raise EpisodeError(f"render.rei_mast must be one of {list(REI_MAST_MODES)}")
    if toilet_key not in REI_TOILET_MODES:
        raise EpisodeError(f"render.rei_toilet must be one of {list(REI_TOILET_MODES)}")
    if beast_key not in REI_BEAST_MODES:
        raise EpisodeError(f"render.rei_beast must be one of {list(REI_BEAST_MODES)}")
    if moth_key not in REI_MOTH_MODES:
        raise EpisodeError(f"render.rei_moth must be one of {list(REI_MOTH_MODES)}")
    if attack_key not in REI_ATTACK_MODES:
        raise EpisodeError(f"render.rei_attack must be one of {list(REI_ATTACK_MODES)}")
    if kiss_key not in REI_KISS_MODES:
        raise EpisodeError(f"render.rei_kiss must be one of {list(REI_KISS_MODES)}")
    if oral_key not in REI_ORAL_MODES:
        raise EpisodeError(f"render.rei_oral must be one of {list(REI_ORAL_MODES)}")
    if pose_key not in REI_POSE_MODES:
        raise EpisodeError(f"render.rei_pose must be one of {list(REI_POSE_MODES)}")
    attack_prefix = ""
    if attack_key == "her":
        attack_prefix = (
            "The succubus initiates: she pounces, torn wings wrap Rei, claws on Rei's hips. "
        )
    else:
        attack_prefix = (
            "Rei initiates: she grabs the succubus by the waist and presses her to the meat wall. "
        )
    filth: str | None = None
    beats: list[Any] = []
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict):
            beats.append(beat)
            continue
        slot = str(beat.get("rei_slot") or "").strip()
        body = _pop_overlay_keys(beat, REI_ESCAPE_ROUTE_KEYS)
        body.pop("rei_slot", None)
        chosen: Any = None
        skip = False
        if slot == "mast":
            field = REI_MAST_OVERLAY_KEYS.get(mast_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "toilet":
            field = REI_TOILET_OVERLAY_KEYS.get(toilet_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "beast":
            field = REI_BEAST_OVERLAY_KEYS.get(beast_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "moth":
            field = REI_MOTH_OVERLAY_KEYS.get(moth_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "attack":
            field = REI_ATTACK_OVERLAY_KEYS.get(attack_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "kiss":
            field = REI_KISS_OVERLAY_KEYS.get(kiss_key) if kiss_key != "off" else None
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "oral":
            field = REI_ORAL_OVERLAY_KEYS.get(oral_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        elif slot == "pose":
            field = REI_POSE_OVERLAY_KEYS.get(pose_key)
            chosen = beat.get(field) if field else None
            skip = not _is_overlay_payload(chosen)
        if skip:
            continue
        expanded = _expand_overlay(body, chosen) if _is_overlay_payload(chosen) else [body]
        after_toilet = bool(filth)
        if slot == "toilet":
            filth = str((REI_TOILET_MODES.get(toilet_key) or {}).get("filth") or "")
        for item in expanded:
            row = dict(item)
            if after_toilet:
                row = _inject_rei_filth(row, filth)
            # Who-initiates is the S17 attack cut only. Kiss / oral / pose / S21
            # already describe their own blocking; prefixing "pounces" onto
            # fours-in (or "presses her to the meat wall" onto orgasm) contradicts
            # the overlay.
            if slot == "attack":
                action = str(row.get("action") or "")
                if attack_prefix and attack_prefix not in action:
                    row["action"] = attack_prefix + action
            beats.append(row)
    if not beats:
        raise EpisodeError("rei-escape: at least one footage beat must stay")
    out["beats"] = beats
    render = dict(out.get("render") or {})
    render["rei_mast"] = mast_key
    render["rei_toilet"] = toilet_key
    render["rei_beast"] = beast_key
    render["rei_moth"] = moth_key
    render["rei_attack"] = attack_key
    render["rei_kiss"] = kiss_key
    render["rei_oral"] = oral_key
    render["rei_pose"] = pose_key
    out["render"] = render
    cards = dict(out.get("cards") or {})
    cards.pop("fail", None)
    out["cards"] = cards
    last = None
    for i in range(len(beats) - 1, -1, -1):
        if isinstance(beats[i], dict):
            last = dict(beats[i])
            hud = dict(last.get("hud") or {})
            hud["complete"] = True
            last["hud"] = last.get("hud") and hud or hud
            last["hud"] = hud
            beats[i] = last
            out["beats"] = beats
            break
    return out


def resolve_episode_options(
    ep: dict[str, Any],
    *,
    story: str | None = None,
    pose: str | None = None,
    toilet: str | None = None,
    gin: str | None = None,
    tsuno: str | None = None,
    appear: str | dict[str, Any] | None = None,
    scenes: str | dict[str, Any] | None = None,
    rei_mast: str | None = None,
    rei_toilet: str | None = None,
    rei_beast: str | None = None,
    rei_moth: str | None = None,
    rei_attack: str | None = None,
    rei_kiss: str | None = None,
    rei_oral: str | None = None,
    rei_pose: str | None = None,
) -> dict[str, Any]:
    """Story + invite pose + toilet + optional events + appear + per-scene + rei-escape, without connect/combat Colab wiring."""
    out = apply_story_route(ep, story=story, scenes=scenes) if _has_story_overlays(ep) else copy.deepcopy(ep)
    out = apply_invite_pose(out, pose=pose)
    out = apply_toilet_route(out, toilet=toilet)
    out = apply_optional_events(out, gin=gin, tsuno=tsuno)
    out = apply_ride_foot_style(out)
    out = apply_appear_route(out, appear=appear)
    return apply_rei_escape_route(
        out,
        mast=rei_mast,
        toilet=rei_toilet,
        beast=rei_beast,
        moth=rei_moth,
        attack=rei_attack,
        kiss=rei_kiss,
        oral=rei_oral,
        pose=rei_pose,
    )


HOSPITAL_WALK_IDS = frozenset({
    "01-cover",
    "04-peek",
    "04-toilet-in",
    "04-gin-lick",
    "04-tsuno-meet",
    "07-kana",
    "07-run",
    "10-shino",
    "11-door",
})
HOSPITAL_WALK_ID_RE = re.compile(r"(?:-walk|-out|-run|-slip)$")


def scrub_planted_action(action: str) -> str:
    """Sex/toilet holds must not also walk the corridor in the same take."""
    out = str(action or "")
    out = PLANTED_WALK_TAIL_RE.sub("", out)
    out = re.sub(r" at (?:brisk )?walking-and-hit pace", " at snappy real-time", out, flags=re.I)
    out = re.sub(r"Aya STEPS RIGHT FAST,?\s*", "Aya is already close. ", out)
    out = re.sub(
        r"Aya STEPS RIGHT toward (?P<who>[A-Za-z]+),?\s*",
        r"Aya is already close to \g<who>. ",
        out,
    )
    out = re.sub(
        r"(Miki|Rei|Kana|Shino|Gin|Tsuno) STEPS RIGHT(?! until)(?: at snappy real-time)?,?\s*",
        r"\1 is already in place. ",
        out,
    )
    out = re.sub(
        r"Aya STEPS IN behind (?P<who>[A-Za-z]+)(?: and STOPS on this same linoleum spot)?",
        r"Aya is already behind \g<who> on this same linoleum spot",
        out,
    )
    if re.search(r"\bWALKS?\b|\bWALKING\b", out) and re.search(
        r"joined at the BASE|on all fours|STAYS SEATED|already seated|SQUATS|jupo|"
        r"feet stay in the air|heels sit beside|held up, both thighs",
        out,
        re.I,
    ):
        out = re.sub(r"\bWALKS?\b RIGHT", "stays", out)
        out = re.sub(r"\bWALKING\b", "holding still", out)
    if TOILET_STALL_RE.search(out):
        return re.sub(r" {2,}", " ", out).strip()
    if "same linoleum spot" not in out.lower() and "same floor spot" not in out.lower():
        if NELSON_HOLD_RE.search(out):
            out = out.rstrip(".") + ". The pair stays on this same floor spot."
        elif PEE_STILL_RE.search(out) or SLIDE_FEET_RE.search(out) or SUPINE_BEFORE_RE.search(out):
            out = out.rstrip(".") + ". The pair stays on this same floor spot."
        else:
            out = out.rstrip(".") + ". They stay on this same floor spot. Feet do not travel."
    return re.sub(r" {2,}", " ", out).strip()


def _delayed_gap_walk(name: str) -> str:
    """Stiff late steps. The newcomer enters from the left, a short step behind Aya."""
    return (
        "Aya WALKS toward the RIGHT, facing RIGHT, fully nude, full body including both feet, "
        "thick extra-viscous sticky grimy brown hospital dirt clinging to her whole body. "
        f"Nude ashen-gray {name} ENTERS from the LEFT edge on the linoleum, a short step behind Aya, facing RIGHT. "
        f"Each of {name}'s knees stays stiff. Each step lands late. The trailing foot slides on the linoleum. "
        "Both arms hang and swing late. The head tips a little to one side. "
        f"{name} KEEPS that short gap behind Aya. Aya SLOWS and STOPS. "
        "Last frame: Aya stopped on the RIGHT half, facing RIGHT, both feet on the linoleum. "
        f"{name} stopped a short step behind toward the LEFT, facing RIGHT, stiff knees, trailing foot on the linoleum."
    )


def _delayed_gap_camera(name: str) -> str:
    return (
        "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including both feet. "
        f"{name} ENTERS from the LEFT edge on the linoleum, a short step behind Aya, stiff knees, trailing foot sliding. "
        "Aya toward the RIGHT, facing RIGHT, then stopped on the RIGHT half. "
        f"{name} stopped a short step behind toward the LEFT. "
        "The right edge stays a dark corridor continuing on."
    )


_SPOT_POSE = {
    "rei": "Rei WALKS IN from the RIGHT edge and STOPS ahead toward the RIGHT in an imposing waiting stance, facing Aya, full body including feet.",
    "kana": "Kana ENTERS from the RIGHT edge already STROKING the erect 20cm, erect penis up, and STOPS mid-corridor facing Aya, full body including feet. Extra-viscous WHITE goo covers Kana from hair to the 20cm shaft to her feet AND the cracked linoleum around her.",
    "shino": "Shino WALKS IN from the RIGHT edge and STOPS, stooping at the lit doorway at the RIGHT edge, full body including feet, the shaft at the front of the groin.",
    "gin": "Gin ENTERS from the LEFT edge on the linoleum, a short step behind Aya, facing RIGHT, stiff knees, each step landing late, full body including both feet.",
    "tsuno": "Tsuno ENTERS from the LEFT edge on the linoleum, a short step behind Aya, facing RIGHT, stiff knees, each step landing late, full body including both feet.",
}


def insert_presence_beats(ep: dict[str, Any]) -> dict[str, Any]:
    """Put a new person in frame before their first act so the act can be I2V.

    The spot itself is the one T2V draw. Rei, Kana, Shino, Gin, and Tsuno each get one.
    The opener stays the first clip. A beat that already ends in -spot is left alone.
    """
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ep
    out = copy.deepcopy(ep)
    cast_rows = out.get("cast") or {}
    built: list[Any] = []
    prev: set[str] = set()
    seen_gpu = False
    for beat in out.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat) or not beat_renders(beat):
            built.append(beat)
            continue
        intended = [str(c) for c in (beat.get("cast") or [])]
        intended_set = set(intended)
        bid = str(beat.get("id") or "")
        added = [c for c in intended if c not in prev and c != "aya"]
        if seen_gpu and added and not bid.endswith("-spot"):
            names = []
            poses = []
            for cid in added:
                row = cast_rows.get(cid) or {}
                names.append(str(row.get("name_en") or cid).strip() or cid)
                poses.append(_SPOT_POSE.get(cid) or f"{names[-1]} WALKS IN from the frame edge and STOPS with Aya, full body including feet.")
            who = " and ".join(names)
            spot_id = f"{bid}-spot"
            sfx = "Quiet corridor, fluorescent buzz, one footstep, HVAC"
            if added == ["tsuno"]:
                action = _delayed_gap_walk("Tsuno")
                camera = _delayed_gap_camera("Tsuno")
            elif added == ["gin"]:
                action = _delayed_gap_walk("Gin")
                camera = _delayed_gap_camera("Gin")
            elif added == ["kana"]:
                action = (
                    "Aya is already in the corridor, fully nude, thick extra-viscous sticky grimy brown hospital dirt clinging to her whole body, facing the RIGHT. "
                    "Kana ENTERS from the RIGHT edge already STROKING the erect 20cm with both hands, a continuous wet pumping, erect penis up, "
                    "and STOPS mid-corridor facing Aya. "
                    "Extra-viscous WHITE goo covers Kana from hair to the 20cm shaft to her feet AND the cracked linoleum around her. "
                    "Kana stays on that mid-corridor spot, still stroking. "
                    "Aya's feet walk one short step and she STOPS in front of Kana, face to face, a short step apart. "
                    "Last frame: Aya in front of Kana, Kana still stroking, WHITE goo on Kana, both full body including feet. "
                    "Motion starts at frame one. Brisk real-time."
                )
                camera = (
                    "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including feet. "
                    "Kana enters from the RIGHT edge and stops mid-corridor facing Aya, stroking the erect 20cm. "
                    "Aya stops in front of Kana."
                )
                sfx = "Quiet corridor, fluorescent buzz, a wet pumping hand, dripping goo, HVAC"
            else:
                action = (
                    "Aya is already in the corridor, fully nude, thick extra-viscous sticky grimy brown hospital dirt clinging to her whole body. "
                    + " ".join(poses)
                    + " They share the frame, a short step apart. Aya takes one step closer and stops. "
                    f"Last frame: Aya and {who} both full body including feet, still a short step apart. "
                    "Motion starts at frame one. Brisk real-time."
                )
                camera = (
                    "PROFILE side-on. Floor runs LEFT to RIGHT. Both adults full body including feet. "
                    f"{who} walks into the frame with Aya."
                )
            built.append({
                "id": spot_id,
                "source": "chain",
                "connect": "chain",
                "trim": {"start": 0, "seconds": 6.0},
                "cast": list(intended),
                "encounter": beat.get("encounter") or "",
                "place": beat.get("place") or "",
                "camera": camera,
                "action": action,
                "voices": [{"who": "aya", "line": "ん"}],
                "sfx": sfx,
                "music": beat.get("music") or "Bass holds",
                "hud": dict(beat.get("hud") or {}),
                "loco": "walk",
                "extra_loras": [],
                "trigger": "",
            })
        built.append(beat)
        seen_gpu = True
        prev = intended_set
    out["beats"] = built
    return out


def apply_default_loco(ep: dict[str, Any]) -> dict[str, Any]:
    """Ward sex/toilet holds stay planted. Walk beats keep a walk cycle.

    The side2d pack otherwise injects 'Adults move LEFT or RIGHT' into every shot,
    so acts try to relocate down the corridor.
    """
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ep
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat):
            continue
        bid = str(beat.get("id") or "")
        action = str(beat.get("action") or "")
        if re.search(r"STEPS SIDEWAYS|WALKS PAST|can pass", action, re.I):
            beat["loco"] = "walk"
            continue
        # Embrace hold/peak omit loco. "feet stay in the air" would otherwise become planted.
        if (
            not str(beat.get("loco") or "").strip()
            and (
                bid.endswith("-hold")
                or bid.endswith("-peak")
                or bid in {"03-kiss-in", "06-doggy-in", "09-join-in", "12-exit-in"}
            )
            and re.search(r"feet stay in the air", action, re.I)
        ):
            continue
        if not str(beat.get("loco") or "").strip():
            walk_words = bool(re.search(r"\bWALKS?\b|\bWALKING\b|\bRUNS?\b|\bSPRINT", action))
            planted_pose = bool(
                re.search(
                    r"joined at the BASE|already seated|STAYS SEATED|on all fours|palms planted|"
                    r"feet stay in the air|heels sit beside|held up, both thighs|woman facing the camera",
                    action,
                    re.I,
                )
            )
            if HOSPITAL_WALK_ID_RE.search(bid) or bid in HOSPITAL_WALK_IDS or (walk_words and not planted_pose):
                beat["loco"] = "run" if re.search(r"\bRUNS?\b|\bSPRINT", action) else "walk"
            else:
                beat["loco"] = "planted"
        if beat_loco(beat) == "planted":
            beat["action"] = scrub_planted_action(action)
    return ep


# Blank appearance fields keep the authored look. A set field replaces that person's clause.
_APPEARANCE_KEYS = ("hair", "color", "face", "bust", "butt", "build", "height", "dirt", "sweat", "clothes", "shaft")
_SHAFT_KEEP = frozenset({"", "今のまま", "default"})
_SHAFT_ON_WORDS = frozenset({"あり", "on"})
_SHAFT_OFF_WORDS = frozenset({"なし", "off"})
_AYA_SHAFT = (
    "clear futanari, erect 24cm human penis, thick human girth, straight heavy pale-tan shaft, "
    "hairless female pussy at the base of the shaft"
)
_SHAFT_OFF_LOOK = "a bare hairless groin"
# hair, color token inside the hair clause, face, dirt phrases longest-first, sweat, clothes, shaft clause or None.
_APPEARANCE: dict[str, dict[str, Any]] = {
    "aya": {
        "name": "Aya",
        "hair": "long straight dark hair past the shoulders, blunt bangs across the forehead",
        "color": "dark hair",
        "face": "a small dark mole on the left cheek, soft oval face, dark brown eyes, thin eyebrows, soft pink lips",
        "dirt": (
            "thick extra-viscous sticky grimy brown hospital dirt clinging to the whole body, the face, hair, neck, breasts, back, belly, arms, hands, hips, inner thighs, legs, feet, and hairless pussy",
            "thick extra-viscous sticky grimy brown hospital dirt clinging to her whole body, her face, hair, neck, breasts, back, belly, arms, hands, hips, inner thighs, legs, feet, and hairless pussy",
            "thick extra-viscous sticky grimy brown hospital dirt clinging to her whole body",
        ),
        "sweat": (
            "visible sweat beads and thick extra-viscous sticky grimy brown hospital dirt",
            "damp dirty bangs stuck to the forehead, the sweat and dirt stay readable on the skin",
            "damp dirty bangs stuck to her forehead",
        ),
        "clothes": ("fully nude, no clothes, no gown", "fully nude"),
        "bust": "C-cup breasts",
        "build": "slender thin body",
        "limbs": "narrow waist, thin arms",
        "butt": "",
        "height": "",
        "shaft": None,
    },
    "miki": {
        "name": "Miki",
        "hair": "short brown bob that sways with each step",
        "color": "brown bob",
        "face": "hollow empty dark eye sockets with no eyeballs",
        "dirt": ("thick extra-viscous sticky grimy brown hospital dirt clinging to the intact purple skin and the hair between the open gashes",),
        "sweat": ("visible sweat beads on the intact purple skin between the open gashes",),
        "clothes": ("fully nude, no clothes, no gown", "fully nude"),
        "shaft": "clear futanari, erect 24cm human penis, thick human girth, straight heavy shaft, the 24cm shaft is the same vivid purple as the hips and torso not pale-tan flesh, flushed dusky-purple glans with a clear corona and visible frenulum, veins along the shaft, no testicles, no scrotum, hairless female pussy at the base",
    },
    "rei": {
        "name": "Rei",
        "hair": "long brown permed hair",
        "color": "brown permed",
        "face": "vacant wide-open tired eyes",
        "dirt": ("thick extra-viscous dark-brown filthy sludge covering her from hair to the 24cm shaft to her feet",),
        "sweat": (),
        "clothes": ("fully nude, no clothes", "fully nude"),
        "shaft": "clear futanari, erect 24cm human penis, thick human girth, straight heavy shaft, the 24cm shaft is the same vivid purple as the hips and torso not pale-tan flesh, flushed dusky-purple glans with a clear corona and visible frenulum, veins along the shaft, no testicles, no scrotum, hairless female pussy at the base",
    },
    "kana": {
        "name": "Kana",
        "hair": "long black hair",
        "color": "black hair",
        "face": "hollow empty dark eye sockets with no eyeballs, visible fangs",
        "dirt": ("grimy dirty extra-viscous filthy slime covering her whole body including the 20cm shaft",),
        "sweat": (),
        "clothes": ("fully nude, no clothes", "fully nude"),
        "shaft": "clear futanari, erect 20cm human penis, thick human girth, straight heavy shaft, the 20cm shaft is the same vivid purple as the hips and torso not pale-tan flesh, flushed dusky-purple glans with a clear corona and visible frenulum, veins along the shaft, no testicles, no scrotum, hairless female pussy at the base",
    },
    "shino": {
        "name": "Shino",
        "hair": "long straight dark hair past the shoulders",
        "color": "dark hair",
        "face": "vacant wide staring monster eyes, seductive feminine face with an alluring slight smile",
        "dirt": ("filmed with grimy dirty stains from hair to the 35cm shaft to her feet",),
        "sweat": (),
        "clothes": ("fully nude, no clothes, no gown", "fully nude"),
        "shaft": "one erect 35cm human penis attached at the front of the groin between the thighs, the base on the front of the pelvis, the shaft pointing FORWARD and UP from the crotch, huge thick human girth, straight heavy shaft, the 35cm shaft is the same pale gray-white as the hips and torso not pale-tan flesh and not purple, gray-white shaft and gray-white glans, the buttocks stay bare, the penis stays on the front groin while she stoops, flushed dusky-gray glans with a clear corona and visible frenulum, veins along the shaft, no testicles, no scrotum, hairless female pussy at the base",
    },
    "gin": {
        "name": "Gin",
        "hair": "long messy gray-white hair past the shoulders",
        "color": "gray-white hair",
        "face": "sunken hollow dark eye sockets, a long wet gray tongue hanging out past the chin, lips pulled back so the gums show",
        "dirt": ("thick extra-viscous sticky grimy brown hospital dirt clinging to the intact ashen skin on the face, the long messy gray-white hair, neck, breasts, back, belly, arms, hands, hips, thighs, legs and feet",),
        "sweat": (),
        "clothes": ("fully nude, no clothes, no gown", "fully nude"),
        "shaft": "no penis, never futanari",
    },
    "tsuno": {
        "name": "Tsuno",
        "hair": "long dark hair past the shoulders",
        "color": "dark hair",
        "face": "A still-beautiful adult woman's face whose LEFT half is cracked and decaying: deep dry fissures across the left cheek and left brow, the right half still pretty, one large single eye in the center of the face, bigger than a normal eye, a single red tear line under that eye. Two small dark horns stand at the hairline.",
        "dirt": ("wet peeling rotting patches and grimy dirty stains on the hips, groin and the 24cm shaft",),
        "sweat": (),
        "clothes": ("fully nude, no clothes", "fully nude"),
        "shaft": "clear futanari, erect 24cm human penis, thick human girth, straight heavy shaft, ashen gray shaft that stays ashen gray not pale-tan flesh, wet peeling rotting patches and grimy dirty stains on the hips, groin and the 24cm shaft, flushed dusky glans with a clear corona and visible frenulum, veins along the shaft, no testicles, no scrotum, hairless female pussy at the base",
    },
    "dog": {
        "name": "Dog",
        "hair": "",
        "color": "",
        "face": "cloudy white eyes",
        "dirt": ("thick extra-viscous sticky grimy brown hospital dirt clinging to the intact black hide",),
        "sweat": (),
        "clothes": (),
        "shaft": "a clear erect 24cm misshapen heavy pale-tan shaft hanging under the belly",
    },
    "slime": {
        "name": "Slime",
        "hair": "",
        "color": "",
        "face": "",
        "dirt": ("grimy brown hospital dirt clinging to the gel",),
        "sweat": (),
        "clothes": ("fully nude",),
        "shaft": "a clear erect 24cm shaft the same translucent green as the hips",
    },
    "anthro": {
        "name": "Anthro",
        "hair": "photographed short gray fur on a human-scale body",
        "color": "gray fur",
        "face": "modest wolf muzzle",
        "dirt": ("grimy brown hospital dirt clinging to the fur",),
        "sweat": (),
        "clothes": ("fully nude",),
        "shaft": "a clear erect 24cm pale-tan shaft from the groin",
    },
}
_APPEARANCE_FORBIDDEN_RE = re.compile(r"\b(?:blood|zombie|corpse|no|never|not|without)\b", re.IGNORECASE)


def _appearance_text(value: Any, where: str) -> str:
    text = str(value or "").strip()
    if not text or text in _SHAFT_KEEP:
        return ""
    if CJK_RE.search(text):
        raise EpisodeError(f"appearance {where} must be English")
    if _APPEARANCE_FORBIDDEN_RE.search(text):
        raise EpisodeError(f"appearance {where} must not use blood, zombie, corpse, no, never, not, or without")
    if len(text) > 240:
        raise EpisodeError(f"appearance {where} is too long")
    return text


def _shaft_mode(value: Any) -> str:
    mapped = resolve_aya_part("shaft", str(value or ""))
    raw = mapped.strip().lower()
    if raw in _SHAFT_KEEP or mapped == "":
        return ""
    if raw in _SHAFT_ON_WORDS or mapped == "on":
        return "on"
    if raw in _SHAFT_OFF_WORDS or mapped == "off":
        return "off"
    if mapped.startswith("clear futanari, erect 24cm"):
        return mapped
    raise EpisodeError("appearance shaft must be 今のまま, あり, or なし")


def _parse_enemy_look(text: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(";") if part.strip()]
        cid = parts[0].lower()
        if cid not in _APPEARANCE or cid == "aya":
            raise EpisodeError(f"appearance enemy must be one of {', '.join(k for k in _APPEARANCE if k != 'aya')}")
        spec: dict[str, str] = {}
        for item in parts[1:]:
            if "=" not in item:
                raise EpisodeError(f"appearance {cid} entry must be key=value")
            key, val = item.split("=", 1)
            key = key.strip().lower()
            if key not in _APPEARANCE_KEYS:
                raise EpisodeError(f"appearance {cid} key must be one of {', '.join(_APPEARANCE_KEYS)}")
            if key == "shaft":
                mode = _shaft_mode(val)
                if mode:
                    spec["shaft"] = mode
            else:
                cleaned = _appearance_text(val, f"{cid}.{key}")
                if cleaned:
                    spec[key] = cleaned
        if spec:
            out[cid] = spec
    return out


def parse_appearance(raw: str | dict[str, Any] | None) -> dict[str, dict[str, str]]:
    """Blank fields and 今のまま drop out. An empty result leaves the episode unchanged."""
    if raw in (None, "", {}):
        return {}
    data: dict[str, Any]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        if text.startswith("{"):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise EpisodeError("appearance JSON is invalid") from exc
            if not isinstance(loaded, dict):
                raise EpisodeError("appearance JSON must be an object")
            data = loaded
        else:
            data = {"enemies": text}
    elif isinstance(raw, dict):
        data = raw
    else:
        raise EpisodeError("appearance must be a dict or text")
    out: dict[str, dict[str, str]] = {}
    aya_raw = data.get("aya") if isinstance(data.get("aya"), dict) else {}
    aya: dict[str, str] = {}
    for key in _APPEARANCE_KEYS:
        if key == "shaft":
            mode = _shaft_mode(aya_raw.get(key) if isinstance(aya_raw, dict) else "")
            if mode:
                aya["shaft"] = mode
        else:
            cleaned = _appearance_text(
                resolve_aya_part(key, aya_raw.get(key) if isinstance(aya_raw, dict) else ""),
                f"aya.{key}",
            )
            if cleaned:
                aya[key] = cleaned
    if aya:
        out["aya"] = aya
    enemies = data.get("enemies")
    if isinstance(enemies, str):
        out.update(_parse_enemy_look(enemies))
    elif isinstance(enemies, dict):
        for cid, spec in enemies.items():
            if cid not in _APPEARANCE or cid == "aya" or not isinstance(spec, dict):
                raise EpisodeError(f"appearance enemy {cid} is unknown")
            built: dict[str, str] = {}
            for key in _APPEARANCE_KEYS:
                if key == "shaft":
                    mode = _shaft_mode(spec.get(key))
                    if mode:
                        built["shaft"] = mode
                else:
                    cleaned = _appearance_text(spec.get(key), f"{cid}.{key}")
                    if cleaned:
                        built[key] = cleaned
            if built:
                out[str(cid)] = built
    elif enemies not in (None, ""):
        raise EpisodeError("appearance enemies must be text or an object")
    return out


def _paint_color(token: str, color: str) -> str:
    last = token.split()[-1]
    if last.lower() in color.lower():
        return color
    return f"{color} {last}"


_HAIR_COLOR_RE = re.compile(
    r"(?:glossy\s+|messy\s+)?"
    r"(?:gray-white|dark|black|brown|blonde|silver|red|blue|pink|white|green)"
    r"(?=\s+(?:wavy\s+|curly\s+)?hair\b)"
)


def _recolor_hair(phrase: str, color: str) -> str:
    """Paint a chosen color onto the first hair-color word. A phrase with no color word stays as written."""
    painted = _paint_color("dark hair", color)
    color_word = painted[: -len(" hair")] if painted.endswith(" hair") else painted
    if _HAIR_COLOR_RE.search(phrase):
        return _HAIR_COLOR_RE.sub(color_word, phrase, count=1)
    return phrase


def _phrase_unique(old: str, owner: str) -> bool:
    if not old:
        return False
    for cid, spec in _APPEARANCE.items():
        if cid == owner:
            continue
        blob = " ".join(str(spec.get(key) or "") for key in ("hair", "face", "shaft"))
        for key in ("dirt", "sweat", "clothes"):
            values = spec.get(key) or ()
            if isinstance(values, str):
                blob += " " + values
            else:
                blob += " " + " ".join(values)
        if old in blob:
            return False
    return True


def _replace_tree(node: Any, old: str, new: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("id", "appearance"):
                continue
            if isinstance(value, str):
                if old in value:
                    node[key] = value.replace(old, new)
            else:
                _replace_tree(value, old, new)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, str):
                if old in value:
                    node[index] = value.replace(old, new)
            else:
                _replace_tree(value, old, new)


def _map_named_sentences(text: str, name: str, old: str, new: str) -> str:
    if not old or old not in text:
        return text
    parts = re.split(r"(?<=\.)\s+", text)
    out: list[str] = []
    for part in parts:
        if old in part and name in part and (name == "Gin" or "Gin" not in part):
            out.append(part.replace(old, new))
        else:
            out.append(part)
    return " ".join(out)


def _replace_phrase(ep: dict[str, Any], owner: str, old: str, new: str) -> None:
    if not old or old == new:
        return
    spec = _APPEARANCE[owner]
    name = str(spec["name"])
    if _phrase_unique(old, owner):
        _replace_tree(ep, old, new)
        return
    row = (ep.get("cast") or {}).get(owner) or {}
    if isinstance(row.get("lock"), str):
        row["lock"] = row["lock"].replace(old, new)
    looks = row.get("looks") if isinstance(row.get("looks"), dict) else {}
    for key, value in list(looks.items()):
        if isinstance(value, str):
            looks[key] = value.replace(old, new)
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        locks = beat.get("cast_lock")
        if isinstance(locks, dict) and isinstance(locks.get(owner), str):
            locks[owner] = locks[owner].replace(old, new)
        for field in ("action", "camera", "place", "environment"):
            value = beat.get(field)
            if isinstance(value, str) and old in value:
                beat[field] = _map_named_sentences(value, name, old, new)


def _append_look(ep: dict[str, Any], owner: str, clause: str) -> None:
    row = (ep.get("cast") or {}).get(owner) or {}
    lock = str(row.get("lock") or "")
    if clause not in lock:
        row["lock"] = (lock.rstrip(" .") + ", " + clause).strip()
    looks = row.get("looks") if isinstance(row.get("looks"), dict) else {}
    for key, value in list(looks.items()):
        if isinstance(value, str) and clause not in value:
            looks[key] = value.rstrip(" .") + ", " + clause
    name = str(_APPEARANCE[owner]["name"])
    line = f"{name}'s look for this shot: {clause}."
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        cast = {str(c) for c in (beat.get("cast") or [])}
        if owner not in cast:
            continue
        locks = beat.get("cast_lock")
        if isinstance(locks, dict) and isinstance(locks.get(owner), str) and clause not in locks[owner]:
            locks[owner] = locks[owner].rstrip(" .") + ", " + clause
        action = str(beat.get("action") or "")
        if line not in action:
            beat["action"] = (action.rstrip() + " " + line).strip()



def _phrase_unique(old: str, owner: str) -> bool:
    if not old:
        return False
    for cid, spec in _APPEARANCE.items():
        if cid == owner:
            continue
        blob = " ".join(str(spec.get(key) or "") for key in ("hair", "face", "shaft"))
        for key in ("dirt", "sweat", "clothes"):
            values = spec.get(key) or ()
            if isinstance(values, str):
                blob += " " + values
            else:
                blob += " " + " ".join(values)
        if old in blob:
            return False
    return True


def _replace_tree(node: Any, old: str, new: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("id", "appearance"):
                continue
            if isinstance(value, str):
                if old in value:
                    node[key] = value.replace(old, new)
            else:
                _replace_tree(value, old, new)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, str):
                if old in value:
                    node[index] = value.replace(old, new)
            else:
                _replace_tree(value, old, new)


def _map_named_sentences(text: str, name: str, old: str, new: str) -> str:
    if not old or old not in text:
        return text
    parts = re.split(r"(?<=\.)\s+", text)
    out: list[str] = []
    for part in parts:
        if old in part and name in part and (name == "Gin" or "Gin" not in part):
            out.append(part.replace(old, new))
        else:
            out.append(part)
    return " ".join(out)


def _replace_phrase(ep: dict[str, Any], owner: str, old: str, new: str) -> None:
    if not old or old == new:
        return
    spec = _APPEARANCE[owner]
    name = str(spec["name"])
    if _phrase_unique(old, owner):
        _replace_tree(ep, old, new)
        return
    row = (ep.get("cast") or {}).get(owner) or {}
    if isinstance(row.get("lock"), str):
        row["lock"] = row["lock"].replace(old, new)
    looks = row.get("looks") if isinstance(row.get("looks"), dict) else {}
    for key, value in list(looks.items()):
        if isinstance(value, str):
            looks[key] = value.replace(old, new)
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        locks = beat.get("cast_lock")
        if isinstance(locks, dict) and isinstance(locks.get(owner), str):
            locks[owner] = locks[owner].replace(old, new)
        for field in ("action", "camera", "place", "environment"):
            value = beat.get(field)
            if isinstance(value, str) and old in value:
                beat[field] = _map_named_sentences(value, name, old, new)


def _append_look(ep: dict[str, Any], owner: str, clause: str) -> None:
    row = (ep.get("cast") or {}).get(owner) or {}
    lock = str(row.get("lock") or "")
    if clause not in lock:
        row["lock"] = (lock.rstrip(" .") + ", " + clause).strip()
    looks = row.get("looks") if isinstance(row.get("looks"), dict) else {}
    for key, value in list(looks.items()):
        if isinstance(value, str) and clause not in value:
            looks[key] = value.rstrip(" .") + ", " + clause
    name = str(_APPEARANCE[owner]["name"])
    line = f"{name}'s look for this shot: {clause}."
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        cast = {str(c) for c in (beat.get("cast") or [])}
        if owner not in cast:
            continue
        locks = beat.get("cast_lock")
        if isinstance(locks, dict) and isinstance(locks.get(owner), str) and clause not in locks[owner]:
            locks[owner] = locks[owner].rstrip(" .") + ", " + clause
        action = str(beat.get("action") or "")
        if line not in action:
            beat["action"] = (action.rstrip() + " " + line).strip()


_ENEMY_LOOK_IDS = ("miki", "rei", "kana", "shino", "gin", "tsuno")
_HUMAN_SKIN_SWAPS = (
    ("vivid purple skin that stays vivid purple from face to hips to groin to the 24cm shaft",
     "natural skin that stays one tone from face to hips to groin to the 24cm shaft"),
    ("vivid purple skin that stays vivid purple from face to hips to groin to the 20cm shaft",
     "natural skin that stays one tone from face to hips to groin to the 20cm shaft"),
    ("very pale gray-white skin that stays pale gray-white from face to hips to groin to the 35cm shaft",
     "natural skin that stays one tone from face to hips to groin to the 35cm shaft"),
    ("ashen gray skin that stays ashen gray", "natural skin that stays one tone"),
    ("the same vivid purple as the hips and torso not pale-tan flesh", "the same tone as the hips"),
    ("the same vivid purple as the hips not pale-tan flesh", "the same tone as the hips"),
    ("open red lacerations and torn gashes across the face, neck, breasts, belly, back, arms, hands, thighs, knees, feet, hips, groin and the 24cm shaft",
     "intact skin across the face, neck, breasts, belly, back, arms, hands, thighs, knees, feet, hips, groin and the 24cm shaft"),
    ("the LEFT half of the face including the left eye and left cheek is obviously festering and rotting, wet peeling burned skin with raw red flesh showing, and the LEFT half of the body including the left breast, left arm and left hip is the same obvious wet rotting raw red flesh",
     "both halves of the face and body stay even"),
    ("hollow empty dark eye sockets with no eyeballs, visible fangs", "clear adult eyes, a soft mouth"),
    ("hollow empty dark eye sockets with no eyeballs", "clear adult eyes"),
    ("sunken hollow dark eye sockets", "clear adult eyes"),
    ("vacant wide-open tired eyes", "clear adult eyes"),
    ("vacant wide staring monster eyes", "clear adult eyes"),
    ("lips pulled back so the gums show", "soft lips"),
    ("patches of skin peeling off the cheeks, shoulders and thighs with red muscle fiber showing in the peeled patches",
     "even skin on the cheeks, shoulders and thighs"),
    ("red muscle fiber showing in the peeled patches", "even skin"),
    ("wet peeling rotting patches", "smooth skin"),
    ("long clawed fingers", "slim hands"),
    ("A still-beautiful adult woman's face whose LEFT half is cracked and decaying: deep dry fissures across the left cheek and left brow, the right half still pretty",
     "A still-beautiful adult woman's face, both halves even and pretty"),
    ("thick extra-viscous dark-brown filthy sludge covering her from hair to the 24cm shaft to her feet",
     "clean skin from hair to the 24cm shaft to her feet"),
    ("the right half of the face and body stays vivid purple, the left-half rot stays readable through the sludge, open wounds across the torso, hips, groin and the 24cm shaft",
     "the face and body stay one even tone"),
    ("visible sweat beads on the intact purple skin between the open gashes", "visible sweat beads on the skin"),
    ("clinging to the intact purple skin and the hair between the open gashes", "clinging to the skin and the hair"),
    ("on the intact purple skin between the open gashes", "on the skin"),
    ("grimy dirty extra-viscous filthy slime covering her whole body including the 20cm shaft", "clean skin"),
    ("the 35cm shaft is the same pale gray-white as the hips and torso not pale-tan flesh and not purple, gray-white shaft and gray-white glans",
     "the 35cm shaft is the same tone as the hips, a flushed glans"),
    ("ashen gray shaft that stays ashen gray not pale-tan flesh, smooth skin and grimy dirty stains on the hips, groin and the 24cm shaft",
     "a shaft the same tone as the hips"),
    ("flushed dusky-purple glans", "flushed glans"),
    ("vivid purple skin that stays vivid purple on the hips, groin and 24cm shaft",
     "natural skin that stays one tone on the hips, groin and 24cm shaft"),
    ("vivid purple skin that stays vivid purple on the hips, groin and 20cm shaft",
     "natural skin that stays one tone on the hips, groin and 20cm shaft"),
    ("vivid purple on the hips, groin and 24cm shaft", "natural skin on the hips, groin and 24cm shaft"),
    ("vivid purple on the hips, groin and 20cm shaft", "natural skin on the hips, groin and 20cm shaft"),
    ("the same pale gray-white as the hips not pale-tan flesh and not purple, gray-white shaft and gray-white glans",
     "the same tone as the hips, a flushed glans"),
    ("hollow empty dark eye sockets, visible fangs", "clear adult eyes, a soft mouth"),
    ("hollow empty dark eye sockets", "clear adult eyes"),
    ("thick extra-viscous dark-brown filthy sludge", "clean skin"),
    ("vivid purple,", "natural skin,"),
    ("purple skin,", "natural skin,"),
    ("the LEFT half of her face and body stays readable as wet rotting raw red flesh on the left eye, left cheek, left breast, left arm and left hip",
     "her face and body stay one even tone"),
    ("grimy dirty extra-viscous filthy slime covering her", "clean skin"),
    ("grimy dirty extra-viscous filthy slime", "clean skin"),
    ("Thick extra-viscous dark-brown filthy sludge on Rei's shaft smears inward with each forward thrust",
     "Rei's shaft stays the same tone as the hips"),
    ("Thick extra-viscous dark-brown filthy sludge on Rei's shaft smears inward",
     "Rei's shaft stays the same tone as the hips"),
    ("thick extra-viscous dark-brown filthy sludge on Rei's shaft smears inward",
     "Rei's shaft stays the same tone as the hips"),
    ("Thick extra-viscous dark-brown filthy sludge coats the shaft",
     "The shaft stays the same tone as the hips"),
    ("Grimy dirty extra-viscous filthy slime stays on Kana's skin", "Kana's skin stays clean"),
    ("The LEFT half of Rei's face and body stays wet rotting raw red flesh",
     "Rei's face and body stay one even tone"),
    ("the same vivid purple as the hips", "the same tone as the hips"),
    ("long decaying clawed demon feet, nails black and split, skin peeling on the fingers and toes", "human feet"),
    ("bare decaying clawed feet", "bare feet"),
    ("sharp claws on those four fingers", "plain nails on those four fingers"),
    ("red muscle fiber showing in those peeled patches", "even skin"),
    ("the intact ashen skin", "the intact skin"),
    ("grimy dirty stains and smooth skin", "smooth skin"),
    ("open red lacerations on the vivid purple face", "a natural adult face"),
    ("open red lacerations across the body", "intact skin across the body"),
    ("at a stiff dragging shambling gait: knees almost straight, each foot SCRAPES the linoleum then lurches forward, "
     "arms hang limp a little ahead of the hips, torso leans forward, the short brown bob SWAYS and bounces with every lurch",
     "at a relaxed walking pace, the short brown bob swaying with each step"),
    ("Miki shambling RIGHT", "Miki walking RIGHT"),
    ("Miki a stiff dragging shambling gait", "Miki a relaxed walk"),
    ("an eerie smile", "a soft smile"),
    ("gums exposed", "soft lips"),
    ("peeling skin with red muscle fiber showing in the peeled patches", "even skin"),
    ("peeling skin with red muscle fiber showing", "even skin"),
    ("peeling skin with even skin", "even skin"),
    ("Nude ashen-gray Gin", "Nude Gin"),
    ("Ashen gray skin stays ashen gray", "Gin's skin stays one even tone"),
    ("The erect ashen-gray 24cm stays ashen gray", "The erect 24cm stays the same tone as the hips"),
    ("erect ashen-gray 24cm shaft that stays ashen gray not pale-tan flesh", "erect 24cm shaft the same tone as the hips"),
    ("erect ashen-gray 24cm", "erect 24cm"),
    ("ashen gray shaft", "shaft"),
    ("Ashen gray skin that stays ashen gray", "Natural skin that stays one tone"),
    ("ashen-gray", ""),
    ("ashen gray", "natural"),
    # Beat lines paraphrase the locks, so the lock sentences above miss them.
    ("dry scratch marks on the skin including the hips, groin and the 20cm shaft",
     "intact skin on the hips, groin and the 20cm shaft"),
    ("dry scratch marks on the skin including the hips and the erect 20cm shaft",
     "intact skin on the hips and the erect 20cm shaft"),
    ("Grimy dirty extra-viscous filthy slime on Kana's skin smears at the join.",
     "Kana's skin stays clean at the join."),
    ("a single red tear line under that eye", "clear skin under that eye"),
    ("Each hand has exactly four long fingers and no fifth finger, plain nails on those four fingers",
     "Each hand has five fingers and plain nails"),
    ("each hand exactly four long fingers with sharp claws", "each hand has five fingers and plain nails"),
    ("Each hand has exactly four long fingers and no fifth finger", "Each hand has five fingers"),
    ("Each hand has exactly four long fingers", "Each hand has five fingers"),
    ("each hand exactly four long fingers", "each hand has five fingers"),
    ("plain nails on those four fingers", "plain nails"),
    ("four long fingers", "five fingers"),
    ("no fifth finger", "five fingers"),
    ("sharp claws", "plain nails"),
    ("a long forked reptile tongue that can reach out and lick", "a human tongue"),
    ("Shino's long forked reptile tongue", "Shino's tongue"),
    ("a long forked reptile tongue", "a human tongue"),
    ("Shino's long reptile tongue", "Shino's tongue"),
    ("The long reptile tongue", "The tongue"),
    ("The forked tongue", "The tongue"),
    ("long forked reptile tongue", "human tongue"),
    ("forked reptile tongue", "human tongue"),
    ("reptile tongue", "tongue"),
    ("forked tongue", "tongue"),
    ("a long wet gray tongue hanging out past the chin", "a human tongue"),
    ("a long wet gray tongue hanging out", "a human tongue hanging out"),
    ("the long wet gray tongue", "the long tongue"),
    ("long arms with hands hanging past mid-thigh, long fingers",
     "two arms of ordinary length and two ordinary hands"),
    ("long arms with hands past mid-thigh", "two arms of ordinary length"),
    ("hands hanging past mid-thigh", "hands at ordinary length"),
    ("hands past mid-thigh", "hands at ordinary length"),
    ("long arms, long fingers", "two ordinary arms and ordinary hands"),
    ("Long arms WRAP", "Both arms WRAP"),
    ("long arms pull", "two arms pull"),
    ("long arms", "two arms"),
    ("Long arms", "Both arms"),
    ("Long fingers KEEP PULLING", "Both hands KEEP PULLING"),
    ("Long fingers PULL", "Both hands PULL"),
    ("Long fingers stay", "Both hands stay"),
    ("long fingers stay", "both hands stay"),
    ("long fingers", "ordinary hands"),
    ("Long fingers", "Both hands"),
    ("very pale gray-white skin", "natural skin"),
    ("the same pale gray-white as the hips not pale-tan flesh", "the same tone as the hips"),
    ("the same pale gray-white as the hips", "the same tone as the hips"),
    ("stays pale gray-white", "stays the same tone as the hips"),
    ("pale gray-white", "the same tone as the hips"),
    ("Gray-white shaft, gray-white glans, the same color as her hips.",
     "A shaft the same tone as the hips, a flushed glans."),
    ("flushed dusky-gray glans", "flushed glans"),
    ("flushed dusky glans", "flushed glans"),
    ("gray-white glans", "flushed glans"),
    ("Gray-white glans", "flushed glans"),
    ("gray-white shaft", "shaft"),
    ("Gray-white shaft", "shaft"),
    ("vacant monster eyes", "clear adult eyes"),
    ("Vacant monster eyes", "Clear adult eyes"),
    ("Miki keeps vacant eyes", "Miki keeps clear adult eyes"),
    ("Rei stays seated, uninjured, vacant,", "Rei stays seated, uninjured, clear adult eyes,"),
    ("Hollow empty dark eye sockets stay on the face.", "Clear adult eyes stay on the face."),
    ("Open red lacerations and torn gashes stay across the face, neck, breasts, belly, back, arms, hands, thighs, knees, feet, hips, groin and the 24cm shaft.",
     "Intact skin stays across the face, neck, breasts, belly, back, arms, hands, thighs, knees, feet, hips, groin and the 24cm shaft."),
)


def _parse_enemy_looks(raw: dict[str, str] | str) -> dict[str, str]:
    """Per-enemy look menu. A string is miki=韓国,rei=今のまま."""
    pairs: dict[str, str] = {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = []
        for part in str(raw).replace("\n", ",").split(","):
            if not part.strip():
                continue
            if "=" not in part:
                raise EpisodeError(f"enemy look needs id=choice, got {part}")
            cid, choice = part.split("=", 1)
            items.append((cid, choice))
    out: dict[str, str] = {}
    for cid, choice in items:
        name = str(cid or "").strip().lower()
        if name not in _ENEMY_LOOK_IDS:
            raise EpisodeError(f"unknown enemy look id {cid}")
        key = canonical_look(str(choice or ""))
        if not key:
            raise EpisodeError(f"unknown look for {name}: {choice}")
        out[name] = key
    return out


def _wire_look_choices(render: dict[str, Any]) -> None:
    """A country look fills hair and face only when those dropdowns are 今のまま. A set dropdown wins."""
    app = dict(render.get("appearance") or {})
    if render.get("aya_look"):
        aya_look = canonical_look(str(render.get("aya_look") or "")) or "keep"
        aya = dict(app.get("aya") or {})
        if aya_look not in ("keep", "other"):
            spec = LOOK_MODES[aya_look]
            if not aya.get("hair") and spec.get("hair"):
                aya["hair"] = spec["hair"]
            if not aya.get("face") and spec.get("face"):
                aya["face"] = spec["face"]
        if aya:
            app["aya"] = aya
        else:
            app.pop("aya", None)
    per_enemy = render.get("enemy_looks") if isinstance(render.get("enemy_looks"), dict) else {}
    if per_enemy or render.get("enemy_look"):
        shared = canonical_look(str(render.get("enemy_look") or "")) if render.get("enemy_look") else ""
        for cid in _ENEMY_LOOK_IDS:
            raw_choice = per_enemy.get(cid, shared)
            if raw_choice in ("", None):
                continue
            choice = canonical_look(str(raw_choice)) or "keep"
            if choice == "keep":
                app.pop(cid, None)
            elif choice == "other":
                if not app.get(cid):
                    app.pop(cid, None)
            else:
                spec = LOOK_MODES[choice]
                row = dict(app.get(cid) or {})
                if spec.get("hair"):
                    row["hair"] = spec["hair"]
                if cid != "tsuno" and spec.get("face"):
                    row["face"] = spec["face"]
                if row:
                    app[cid] = row
    if app:
        render["appearance"] = app
    elif "appearance" in render:
        render.pop("appearance", None)


def _swap_human_skin(value: Any) -> Any:
    if isinstance(value, str):
        out = value
        for old, new in _HUMAN_SKIN_SWAPS:
            out = out.replace(old, new)
        return out
    if isinstance(value, list):
        return [_swap_human_skin(item) for item in value]
    if isinstance(value, dict):
        return {key: _swap_human_skin(item) for key, item in value.items()}
    return value


def apply_human_skin(ep: dict[str, Any]) -> dict[str, Any]:
    """Drop infection marks after the act is chosen. Shaft length, height, horns, and the single eye stay."""
    return _swap_human_skin(ep)

def apply_appearance(ep: dict[str, Any]) -> dict[str, Any]:
    """Rewrite look clauses for set fields. No set field leaves every string as authored."""
    specs = (ep.get("render") or {}).get("appearance") or {}
    if not isinstance(specs, dict) or not specs:
        return ep
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        raise EpisodeError("appearance custom is only for hospital-exit-adult")
    out = ep
    for cid, fields in specs.items():
        if cid not in _APPEARANCE or not isinstance(fields, dict):
            raise EpisodeError(f"appearance {cid} is unknown")
        spec = _APPEARANCE[cid]
        hair = str(spec.get("hair") or "")
        if fields.get("hair"):
            hair_new = str(fields["hair"])
            if fields.get("color"):
                hair_new = _recolor_hair(hair_new, str(fields["color"]))
            if hair:
                _replace_phrase(out, cid, hair, hair_new)
            else:
                _append_look(out, cid, hair_new)
        elif fields.get("color"):
            if not hair or not spec.get("color"):
                _append_look(out, cid, f"hair color {fields['color']}")
            else:
                painted = hair.replace(str(spec["color"]), _paint_color(str(spec["color"]), fields["color"]), 1)
                _replace_phrase(out, cid, hair, painted)
        if fields.get("face"):
            face = str(spec.get("face") or "")
            if face:
                _replace_phrase(out, cid, face, fields["face"])
            else:
                _append_look(out, cid, fields["face"])
        for key in ("bust", "butt", "build", "height"):
            if not fields.get(key):
                continue
            old = str(spec.get(key) or "")
            new = str(fields[key])
            if old:
                _replace_phrase(out, cid, old, new)
            else:
                _append_look(out, cid, new)
            if key == "build":
                limbs = build_limbs_for(new)
                old_limbs = str(spec.get("limbs") or "")
                if limbs and old_limbs:
                    _replace_phrase(out, cid, old_limbs, limbs)
        if fields.get("sweat"):
            sweat_phrases = spec.get("sweat") or ()
            replacement = str(fields["sweat"])
            whole = replacement in AYA_SWEAT_PHRASES
            if sweat_phrases:
                for phrase in sweat_phrases:
                    if whole and phrase.startswith("visible sweat beads and thick"):
                        # The dirt clause continues in the same sentence. Swap only the sweat lead-in.
                        _replace_phrase(out, cid, "visible sweat beads and ", f"{replacement}, ")
                    elif whole:
                        _replace_phrase(out, cid, phrase, replacement)
                    elif phrase.startswith("visible sweat beads and thick"):
                        _replace_phrase(out, cid, phrase, f"{replacement} and thick extra-viscous sticky grimy brown hospital dirt")
                    elif phrase.startswith("damp dirty bangs"):
                        _replace_phrase(out, cid, phrase, replacement)
                    else:
                        _replace_phrase(out, cid, phrase, replacement)
            else:
                _append_look(out, cid, replacement)
        if fields.get("dirt"):
            for phrase in spec.get("dirt") or ():
                _replace_phrase(out, cid, phrase, fields["dirt"])
            if not spec.get("dirt"):
                _append_look(out, cid, fields["dirt"])
        if fields.get("clothes"):
            clothes = str(fields["clothes"])
            phrases = spec.get("clothes") or ()
            if phrases:
                for phrase in phrases:
                    _replace_phrase(out, cid, phrase, clothes)
            else:
                _append_look(out, cid, clothes)
            name = str(spec["name"])
            for beat in out.get("beats") or []:
                if not isinstance(beat, dict):
                    continue
                cast = [str(c) for c in (beat.get("cast") or [])]
                if cid not in cast or "Both stay fully nude" not in str(beat.get("action") or ""):
                    continue
                clothed = [c for c in cast if (specs.get(c) or {}).get("clothes")]
                if len(clothed) == 1:
                    other_ids = [c for c in cast if c != cid]
                    other = _APPEARANCE.get(other_ids[0], {}).get("name", "The other adult") if len(other_ids) == 1 else "The other adult"
                    beat["action"] = str(beat["action"]).replace(
                        "Both stay fully nude",
                        f"{name} wears {clothes}. {other} stays fully nude",
                    )
                elif cid == clothed[0]:
                    beat["action"] = str(beat["action"]).replace(
                        "Both stay fully nude",
                        "Both wear the clothes written in the look",
                    )
        shaft = fields.get("shaft") or ""
        grown = _AYA_SHAFT if shaft == "on" else shaft if shaft not in ("", "off") else ""
        if grown:
            if cid == "aya":
                _replace_phrase(
                    out,
                    "aya",
                    "female body, tired determined expression",
                    f"female body, {grown}, tired determined expression",
                )
                row = (out.get("cast") or {}).get("aya") or {}
                if isinstance(row.get("lock"), str) and grown not in row["lock"] and "female body" in row["lock"]:
                    row["lock"] = row["lock"].replace("female body", f"female body, {grown}", 1)
                for beat in out.get("beats") or []:
                    if not isinstance(beat, dict):
                        continue
                    action = str(beat.get("action") or "")
                    # Walks that remove the grown shaft stay removed. The look must not put it back.
                    if "No penis" in action or "The grown shaft is gone" in action:
                        beat["action"] = action.replace(f", {grown}", "")
                        locks = beat.get("cast_lock") if isinstance(beat.get("cast_lock"), dict) else {}
                        base = str(locks.get("aya") or (out.get("cast") or {}).get("aya", {}).get("lock") or "")
                        if grown in base:
                            locks = dict(locks)
                            locks["aya"] = base.replace(f", {grown}", "")
                            beat["cast_lock"] = locks
                        continue
                    locks = beat.get("cast_lock")
                    if isinstance(locks, dict) and isinstance(locks.get("aya"), str) and grown not in locks["aya"] and "female body" in locks["aya"]:
                        locks["aya"] = locks["aya"].replace("female body", f"female body, {grown}", 1)
                    for field in ("action", "camera"):
                        value = beat.get(field)
                        if not isinstance(value, str) or "female body" not in value:
                            continue
                        parts = re.split(r"(?<=\.)\s+", value)
                        built: list[str] = []
                        for part in parts:
                            if "Aya" in part and "Gin" not in part and "female body" in part and grown not in part:
                                built.append(part.replace("female body", f"female body, {grown}", 1))
                            else:
                                built.append(part)
                        beat[field] = " ".join(built)
            elif spec.get("shaft") == "no penis, never futanari":
                _replace_phrase(out, cid, "no penis, never futanari", grown)
            elif not spec.get("shaft"):
                _append_look(out, cid, grown)
        elif shaft == "off":
            clause = spec.get("shaft")
            if clause and clause != "no penis, never futanari":
                _replace_phrase(out, cid, str(clause), _SHAFT_OFF_LOOK)
                token = ""
                for piece in ("erect 20cm", "erect 35cm", "erect ashen-gray 24cm", "erect 24cm"):
                    if piece in str(clause) or (cid == "tsuno" and piece == "erect ashen-gray 24cm"):
                        token = piece
                        break
                if cid == "tsuno":
                    token = "erect ashen-gray 24cm"
                name = str(spec["name"])
                others = [
                    str(_APPEARANCE[other]["name"])
                    for other, row in _APPEARANCE.items()
                    if other != cid and row.get("shaft") and other != "aya"
                ]
                if token:
                    for beat in out.get("beats") or []:
                        if not isinstance(beat, dict):
                            continue
                        for field in ("action", "camera"):
                            value = beat.get(field)
                            if not isinstance(value, str) or token not in value:
                                continue
                            parts = re.split(r"(?<=\.)\s+", value)
                            built: list[str] = []
                            for part in parts:
                                if token in part and name in part and not any(other in part for other in others):
                                    swapped = part
                                    for prefix in (f"The {token}", f"the {token}", token):
                                        if prefix in swapped:
                                            swapped = swapped.replace(prefix, _SHAFT_OFF_LOOK)
                                            break
                                    built.append(swapped)
                                else:
                                    built.append(part)
                            beat[field] = " ".join(built)
    return out

def _missionlg_beat(beat: dict[str, Any]) -> bool:
    """M-shape insert and peak: partner kneels between the open legs. Walks stay off."""
    action = str(beat.get("action") or "").lower()
    if "m-shape" not in action or "kneel" not in action or "between" not in action:
        return False
    return not str(beat.get("id") or "").endswith("-walk")


def _missionary_roles(beat: dict[str, Any]) -> tuple[str, str]:
    """Who is on her back, and who is above. Gin-on-her-back keeps Aya above."""
    low = str(beat.get("action") or "").lower()
    names = {
        "miki": "Miki",
        "rei": "Rei",
        "kana": "Kana",
        "shino": "Shino",
        "gin": "Gin",
        "tsuno": "Tsuno",
        "slime": "Slime",
        "anthro": "Anthro",
    }
    if "gin on her back" in low or "gin stays on her back" in low:
        return "Gin", "Aya"
    cast = [str(item) for item in beat.get("cast") or []]
    others = [names[item] for item in cast if item in names]
    partner = others[0] if others else "The partner"
    return "Aya", partner


def _apply_missionary_sample(beat: dict[str, Any]) -> None:
    """Replace the kneel M-shape with the published flat-on-back sample. Off leaves the JSON."""
    receiver, partner = _missionary_roles(beat)
    original = str(beat.get("action") or "")
    shaft = ""
    for piece in (
        "the erect 24cm the same vivid purple as the hips not pale-tan flesh, wet peeling rotting patches on the shaft",
        "the erect 35cm",
        "the erect 20cm",
        "the erect ashen-gray 24cm",
        "the grown erect 24cm",
    ):
        if piece in original:
            shaft = piece
            break
    action = (
        f"{receiver} lies flat on her back on the ground, legs bent and apart. "
        f"{partner} faces her from above with the body supported on both forearms. "
        f"{partner}'s penis stays inside {receiver}'s vagina during slow, continuous thrusts. "
        "Both faces and the hip connection stay visible throughout. "
        "No ejaculation. The penis does not withdraw. The pose does not change. "
        "One continuous take. The camera stays static."
    )
    if shaft:
        action += f" The shaft stays {shaft}."
    beat["action"] = action
    beat["camera"] = (
        "Medium lateral shot at ground height. The camera stays static. "
        "Both faces and the hip connection stay visible throughout. "
        f"{receiver} lies flat on her back. {partner} is above her, supported on both forearms."
    )
    beat["steps"] = 10
    beat["sampler"] = "er_sde"
    trigger = str(beat.get("trigger") or "").replace("MISSIONLG", "").strip()
    if "missionary_renderoverse" not in trigger:
        trigger = (trigger + "\nmissionary_renderoverse").strip()
    beat["trigger"] = trigger


_ENEMY_WOMEN = frozenset({"miki", "rei", "kana", "shino", "gin", "tsuno", "slime", "anthro"})


def _strip_jpn_trigger(trigger: str) -> str:
    lines: list[str] = []
    for line in str(trigger or "").split("\n"):
        tokens = [tok for tok in line.split(" ") if tok and tok != JPNMOANS_TRIGGER]
        if tokens:
            lines.append(" ".join(tokens))
    return "\n".join(lines).strip()


def apply_cast_voices(ep: dict[str, Any]) -> dict[str, Any]:
    """Aya's erotic-voice slot is Aerith. An enemy woman's line loads Yuffie.

    The old moan file stays registered and is not stacked. Names stay out of the prompt.
    A beat where both speak loads both files. One clip still has one audio track.
    Ward only. Other episodes keep their own voice files.
    """
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ep
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict) or is_ui_beat(beat):
            continue
        whos = {str(item.get("who") or "") for item in beat_vocals(beat)}
        aya = "aya" in whos
        enemy = bool(whos & _ENEMY_WOMEN)
        entries = extra_lora_entries(beat)
        keys = {key for key, _strength in entries}
        changed = False
        if "jpnmoans" in keys:
            repl = "aerith" if aya or not enemy else "yuffie"
            entries = [
                (repl, float(LORA_STRENGTHS[repl])) if key == "jpnmoans" else (key, strength)
                for key, strength in entries
            ]
            keys = {key for key, _strength in entries}
            changed = True
        if enemy and "yuffie" not in keys:
            entries.append(("yuffie", float(LORA_STRENGTHS["yuffie"])))
            changed = True
        if not changed:
            continue
        beat["extra_loras"] = [[key, strength] for key, strength in entries]
        if JPNMOANS_TRIGGER in str(beat.get("trigger") or ""):
            beat["trigger"] = _strip_jpn_trigger(str(beat.get("trigger") or ""))
    return ep


def apply_card_loras(ep: dict[str, Any]) -> dict[str, Any]:
    """Form choices. Off leaves the beat extras alone."""
    render = ep.get("render") or {}
    mission = canonical_missionlg(str(render.get("missionlg") or "")) == "on"
    messy = canonical_messyblow(str(render.get("messyblow") or "")) == "on"
    close = canonical_closeup(str(render.get("closeup") or "")) == "on"
    if not (mission or messy or close):
        return ep
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        entries = extra_lora_entries(beat)
        keys = {key for key, _strength in entries}
        changed = False
        if messy and "blowjob" in keys:
            entries = [
                ("messyblow", float(LORA_STRENGTHS["messyblow"])) if key == "blowjob" else (key, strength)
                for key, strength in entries
            ]
            trigger = str(beat.get("trigger") or "")
            if "bl0w_j0b" in trigger:
                beat["trigger"] = trigger.replace("bl0w_j0b", "").strip()
            keys = {key for key, _strength in entries}
            changed = True
        if mission and _missionlg_beat(beat) and "missionlg" not in keys:
            entries.append(("missionlg", float(LORA_STRENGTHS["missionlg"])))
            keys.add("missionlg")
            _apply_missionary_sample(beat)
            changed = True
        if close and "anuspussy" in keys and "closeup" not in keys:
            entries.append(("closeup", float(LORA_STRENGTHS["closeup"])))
            changed = True
        if changed:
            beat["extra_loras"] = [[key, strength] for key, strength in entries]
    return ep


_SALIVA_PART = "A saliva string stretches between the parting lips."
_GLANS_REMNANT = (
    " A small remnant of thick WHITE semen stays at the urethral opening on the tip of the glans."
)
_SHAFT_OVERFLOW = "Thick WHITE goo OVERFLOWS from the join down the buried shaft and over the groin."
_ANAL_RIM_OVERFLOW = (
    "Thick WHITE goo OVERFLOWS from the anus at the join and stays on the rim of the anus."
)
_LIMB_COUNT = "Each adult keeps one head, two arms, and two legs."
_WHOLE_BODY = "Each adult stays one whole body."
_GIN_NO_PENIS = "Gin has a female body, no penis."
_GIN_FEMALE = "Gin has a female body and a hairless pussy."
_FACIAL_CUM_IDS = frozenset({"04-gin-mouth", "09-kana-facial", "04-tsuno-wait"})
_LEFT_FOOT = (
    " Aya's left foot stays inside the frame, toes visible, beside the right foot. "
    "Both of Aya's feet stay inside the frame."
)
_JO_BEND_RE = re.compile(
    r"(Aya|Gin) BENDS her knees\. Her face and chest LOWER onto the linoleum\. "
    r"Her hips RISE\. Both legs open wide to the LEFT and RIGHT\. "
    r"Both soles stay on the linoleum\. The cleft faces UP\."
)
_JO_LAST_RE = re.compile(
    r"Last frame: (Aya|Gin)'s face and chest on the linoleum, hips high, both legs open wide, "
    r"each thigh joined at its hip, heels on the linoleum, the cleft up\."
)


def _kiss_parting_string(action: str) -> str:
    """When a french kiss ends, a saliva string stretches between the parting lips."""
    low = action.lower()
    if any(
        token in low
        for token in ("saliva string", "drool strand", "wet strand", "string hangs", "string between")
    ):
        return action
    kiss = bool(re.search(r"french kiss|tongues intertwine|mouths meet|mouths join", low))
    parted = any(
        token in low
        for token in ("mouths part", "mouths leave", "mouth leaves", "mouths just parted")
    )
    leaves = "steps out of the frame" in low or "fades completely" in low
    if not kiss and not parted:
        return action
    if not parted and not leaves and " pushes " not in low:
        return action
    swaps = (
        ("Then the mouths slowly part.", f"Then the mouths slowly part. {_SALIVA_PART}"),
        ("Then the mouths part.", f"Then the mouths part. {_SALIVA_PART}"),
        ("mouths just parted.", f"mouths just parted. {_SALIVA_PART}"),
        (". Mouths part.", f". Mouths part. {_SALIVA_PART}"),
        ("Mouths leave.", f"Mouths leave. {_SALIVA_PART}"),
        (
            "Then Aya's mouth leaves Gin's mouth.",
            f"Then Aya's mouth leaves Gin's mouth. {_SALIVA_PART}",
        ),
    )
    for old, new in swaps:
        if old in action:
            return action.replace(old, new, 1)
    if kiss:
        step = re.search(r"Then [A-Z][a-z]+ steps out of the frame", action)
        if step:
            return action[: step.start()] + _SALIVA_PART + " " + action[step.start() :]
        fade = re.search(r"Then [A-Z][a-z]+ FADES COMPLETELY OUT OF FRAME", action)
        if fade and re.search(
            r"french kiss|tongues intertwine|mouths joined",
            action[max(0, fade.start() - 500) : fade.start()],
            re.I,
        ):
            return action[: fade.start()] + _SALIVA_PART + " " + action[fade.start() :]
        push = re.search(r"Then [A-Z][a-z]+ PUSHES", action)
        if push and "french kiss" in action[max(0, push.start() - 220) : push.start()].lower():
            return action[: push.start()] + _SALIVA_PART + " " + action[push.start() :]
    return action


def _jo_bend_turn(match: re.Match[str]) -> str:
    name = match.group(1)
    return (
        f"{name} starts in true profile facing RIGHT. "
        f"{name} BENDS her knees and turns her body ninety degrees toward the LEFT until her chest faces the lens. "
        f"She opens both legs a little. "
        f"Then her head lowers onto the floor, her back arches, and both legs open into a wide V. "
        f"Her head stays on the floor nearest the lens. Her eyes stay on the lens. "
        f"Both arms rest on the floor beside the head. The hips stay high. "
        f"Both soles stay on the floor, one out to the LEFT and one out to the RIGHT. "
        f"The cleft and the hairless pussy face the lens. "
        f"She holds this pose. The camera sits at the head, the far side from a view behind the hips."
    )


def _jo_last_pose(match: re.Match[str]) -> str:
    name = match.group(1)
    return (
        f"Last frame: {name} holds the pose, head on the floor nearest the lens, eyes on the lens, "
        f"back arched, both legs in a wide V, both soles on the floor, "
        f"the cleft and the hairless pussy facing the lens."
    )


_FOURS_HOLD = "HOLD still joined at the BASE until the last frame."
_FOURS_PISTON = (
    "After the shaft reaches the BASE, the hips move FORWARD and BACK in short presses for the rest of the take. "
    "Each forward press meets the buttocks. The glans stays inside the anus. The shaft stays buried to the root."
)
_OLD_PENIS_CLIMAX = (
    "This video depicts part of sexual intercourse climax, the female character performs powerful, "
    "intense thrusts with her penis inside her partner and cums inside of her"
)
_ANAL_CLIMAX = (
    "This video depicts part of sexual intercourse climax. "
    "The adult who holds the shaft keeps it inside the anus and cums inside the anus. "
    "The hairless pussy stays a closed slit under the anus. "
    "The same two adults stay in the frame."
)
_ANAL_ENTRY_LEAD = (
    "The shaft travels into the anus. The hairless pussy stays a closed slit under the anus."
)
_ANAL_PRESS_LEAD = (
    "The glans stays pressed on the closed anus. The shaft stays outside. "
    "The hairless pussy stays a closed slit under the anus."
)
_ANAL_ONLY = (
    " The shaft uses the anus only. The hairless pussy stays a closed slit under the anus."
)
_SHAFT_HEADING_RE = re.compile(
    r"([A-Za-z]+)'s chest, hips, and knees (?:turn to )?face LEFT, the same direction Aya's chest faces\. "
    r"\1's side faces the camera, the same as Aya's side\. "
    r"\1's breasts point LEFT toward Aya's head\. "
    r"\1's face looks down at Aya's back\. "
    r"\1's spine stays parallel to Aya's spine\."
)
_SHAFT_CAM_RE = re.compile(
    r"([A-Za-z]+)'s hips (move onto|stay on) the same centerline directly behind Aya's buttocks, "
    r"chest and knees facing LEFT, the same direction as Aya"
    r"(?:, one hand on her hip\. Both face LEFT|\. \1's side faces the camera)\."
)
_WALL_CAM_RE = re.compile(
    r"The shaft person's hips (move onto|stay on) the same centerline directly behind Aya's buttocks\. "
    r"Both chests face LEFT\. Both sides face the camera\. The spines stay parallel\."
)


def _shaft_yaw_from_profile(match: re.Match[str]) -> str:
    """Aya stays. The shaft adult leaves left true profile by a small yaw to the right."""
    name = match.group(1)
    if "turn to" in match.group(0):
        return (
            f"{name} starts in left true profile. {name}'s side faces the camera. "
            f"{name} turns the torso a little toward the RIGHT from that left true profile "
            f"until the body angle matches Aya. "
            f"{name}'s feet and soles turn with the torso and point the same way as Aya's feet and soles. "
            f"{name}'s face looks down at Aya's back."
        )
    return (
        f"{name} stays a little toward the RIGHT from left true profile, the same body angle as Aya. "
        f"{name}'s side faces the camera. "
        f"{name}'s feet and soles point the same way as Aya's feet and soles. "
        f"{name}'s face looks down at Aya's back."
    )


def _shaft_cam_yaw(match: re.Match[str]) -> str:
    raw, verb = match.group(1), match.group(2)
    name = "The partner" if raw.lower() == "partner" else raw
    if verb == "move onto":
        pose = (
            f"{name} starts in left true profile and turns a little toward the RIGHT, "
            f"the same body angle as Aya."
        )
    else:
        pose = (
            f"{name} stays a little toward the RIGHT from left true profile, "
            f"the same body angle as Aya."
        )
    hand = " One hand stays on her hip." if "one hand" in match.group(0) else ""
    return (
        f"{raw}'s hips {verb} the same centerline directly behind Aya's buttocks. "
        f"{pose} "
        f"{name}'s feet and soles point the same way as Aya's feet and soles.{hand}"
    )


def _shaft_wall_cam_yaw(match: re.Match[str]) -> str:
    verb = match.group(1)
    if verb == "move onto":
        pose = (
            "The shaft person starts in left true profile and turns a little toward the RIGHT, "
            "the same body angle as Aya."
        )
    else:
        pose = (
            "The shaft person stays a little toward the RIGHT from left true profile, "
            "the same body angle as Aya."
        )
    return (
        f"The shaft person's hips {verb} the same centerline directly behind Aya's buttocks. "
        f"{pose} "
        "The shaft person's feet and soles point the same way as Aya's feet and soles."
    )


def _anal_semen_site(action: str) -> bool:
    """The visible semen is already placed on the open anus or its rim."""
    low = action.lower()
    if "anus" not in low and "ring" not in low:
        return False
    return any(
        phrase in low
        for phrase in (
            "inside the anus",
            "in the anus",
            "open anus",
            "from the ring",
            "rim of the anus",
        )
    )


def _glans_remnant_due(bid: str, action: str) -> bool:
    """After ejaculation, a remnant stays at the urethral opening once the shaft is outside."""
    low = action.lower()
    if "urethral opening" in low:
        return False
    if any(
        phrase in low
        for phrase in (
            "drips from the ring",
            "dripping from the ring",
            "from inside the open anus",
            "from the open anus",
            "on the rim of the anus",
        )
    ):
        return False
    if bid in _FACIAL_CUM_IDS:
        return "ejaculat" in low or "semen" in low
    left = "moves the hips back once" in low or "moves the hips up once" in low
    outside = (
        "shaft stays outside" in low
        or "outside the anus" in low
        or "the glans clears the rim" in low
    )
    return left and outside and ("semen" in low or "white goo" in low)


def _rear_anal_pose(action: str) -> bool:
    """All-fours and wall rear. The closed slit stays visible. The shaft uses the anus."""
    low = action.lower()
    if "between the open thighs" not in low and "between the calves" not in low:
        return False
    if "into the pussy" in low or "inside the pussy" in low:
        return False
    return "anus" in low


def _rear_anal_seated(action: str) -> bool:
    low = action.lower()
    if not _rear_anal_pose(action) or "leaves the anus" in low:
        return False
    return any(
        phrase in low
        for phrase in ("into the anus", "inside the anus", "in the anus", "buried in the anus")
    )


def _lock_rear_anal(action: str, trigger: str) -> tuple[str, str]:
    """Lead the prompt with the anus. The old climax line names a penis and no hole."""
    if not _rear_anal_pose(action):
        return action, trigger
    seated = _rear_anal_seated(action)
    if seated and "uses the anus only" not in action.lower():
        action = action.rstrip(".") + "." + _ANAL_ONLY
    low = action.lower()
    if _OLD_PENIS_CLIMAX in trigger:
        trigger = trigger.replace(_OLD_PENIS_CLIMAX, _ANAL_CLIMAX)
    elif seated and "anus" not in trigger.lower():
        if "cums inside" in trigger.lower():
            trigger = _ANAL_CLIMAX + ("\n" + trigger if trigger.strip() else "")
        elif not trigger.strip():
            trigger = _ANAL_ENTRY_LEAD
    elif (
        not trigger.strip()
        and "pressed on the closed anus" in low
        and "in the anus" not in low
        and "into the anus" not in low
    ):
        trigger = _ANAL_PRESS_LEAD
    return action, trigger


def apply_pose_notes(ep: dict[str, Any]) -> dict[str, Any]:
    """October pose notes. Stored LoRA cards stay.

    All-fours entry keeps short presses after the shaft seats. The shaft adult yaws a little
    toward the right so the feet match Aya. After withdrawal the pelvis freezes.
    All-fours and wall rear keep the shaft in the anus. The prompt lead says so.
    """
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ep
    ward = surface_is_ward(ep)
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        bid = str(beat.get("id") or "")
        action = str(beat.get("action") or "")
        if not action:
            continue
        action = _kiss_parting_string(action)
        if (
            "between the open thighs" in action
            and "MOVES the hips FORWARD once" in action
            and "FORWARD and BACK" not in action
            and _FOURS_HOLD in action
        ):
            action = action.replace(_FOURS_HOLD, _FOURS_PISTON)
        camera = str(beat.get("camera") or "")
        thighs = "between the open thighs" in action
        calves = "between the calves" in action or "between the calves" in camera
        if "side faces the camera" in action and (thighs or calves):
            action = _SHAFT_HEADING_RE.sub(_shaft_yaw_from_profile, action)
        if thighs and "side faces the camera" in action:
            camera = _SHAFT_CAM_RE.sub(_shaft_cam_yaw, camera)
        if calves:
            camera = _WALL_CAM_RE.sub(_shaft_wall_cam_yaw, camera)
        low = action.lower()
        if "moves the hips back once" in low and "hips stay back" in low and "pelvises freeze" not in low:
            action = action.rstrip(".") + (
                ". After the glans clears the rim, both pelvises freeze on that back mark. "
                "The hips stay back until the last frame."
            )
        if bid.endswith("-jo-set"):
            action = _JO_BEND_RE.sub(_jo_bend_turn, action)
            action = _JO_LAST_RE.sub(_jo_last_pose, action)
        if bid in ("04-gin-lick", "09-kana-kiss", "09-kana-facial") and "one continuous take" not in low:
            action = action.rstrip(".") + "." + _SAME_TAKE
        if bid == "09-kana-facial" and not ward:
            action = action.replace("The same door stays behind Aya. ", "")
            action = action.replace("The same door stays behind Aya", "")
            camera = camera.replace("The same door stays behind Aya. ", "")
            camera = camera.replace("The same door stays behind Aya", "")
        beat["camera"] = camera
        low = action.lower()
        if bid == "04-gin-spitkiss" and "left foot stays inside" not in low:
            action = action.rstrip(".") + "." + _LEFT_FOOT
            beat["camera"] = (
                "PROFILE side-on. Wide full-body. Aya stays on her back. "
                "Aya's left foot and Aya's right foot both stay inside the frame, toes visible. "
                "Both heads and all four feet stay inside the frame. "
                "Both mouths stay readable. Floor runs LEFT to RIGHT."
            )
        if _anal_semen_site(action):
            action = action.replace(_SHAFT_OVERFLOW, _ANAL_RIM_OVERFLOW)
            action = action.replace("WHITE goo is on the join", "WHITE goo is on the rim of the anus")
            action = action.replace("WHITE goo on the join", "WHITE goo on the rim of the anus")
            action = action.replace(
                "WHITE goo pooled at the join and running down",
                "WHITE goo on the rim of the anus",
            )
        action = action.replace(_LIMB_COUNT, _WHOLE_BODY)
        if bid == "04-gin-lick":
            action = action.replace(_GIN_NO_PENIS, _GIN_FEMALE)
        if bid == "04-gin-wait" and any(key == "synth" for key, _strength in extra_lora_entries(beat)):
            beat["extra_loras"] = [
                [key, strength] for key, strength in extra_lora_entries(beat) if key != "synth"
            ]
        if _glans_remnant_due(bid, action):
            action = action.rstrip(".") + "." + _GLANS_REMNANT
        action, trig = _lock_rear_anal(action, str(beat.get("trigger") or ""))
        if trig != str(beat.get("trigger") or ""):
            beat["trigger"] = trig
        beat["action"] = re.sub(r" {2,}", " ", action).strip()
    return ep


def prepare_episode(
    ep: dict[str, Any],
    *,
    connect_override: str | None = None,
    end_connect_override: str | None = None,
    camera_pack_override: str | None = None,
    preset_override: str | None = None,
    combat_override: str | None = None,
    story_override: str | None = None,
    invite_pose_override: str | None = None,
    ride_bent_override: str | None = None,
    ride_column_override: str | None = None,
    toilet_override: str | None = None,
    gin_override: str | None = None,
    tsuno_override: str | None = None,
    dog_override: str | None = None,
    species_override: str | None = None,
    appear_override: str | dict[str, Any] | None = None,
    scenes_override: str | dict[str, Any] | None = None,
    rei_mast_override: str | None = None,
    rei_toilet_override: str | None = None,
    rei_beast_override: str | None = None,
    rei_moth_override: str | None = None,
    rei_attack_override: str | None = None,
    rei_kiss_override: str | None = None,
    rei_oral_override: str | None = None,
    rei_pose_override: str | None = None,
    appearance_override: str | dict[str, Any] | None = None,
    checkpoint_override: str | None = None,
    missionlg_override: str | None = None,
    messyblow_override: str | None = None,
    closeup_override: str | None = None,
    place_override: str | None = None,
    time_override: str | None = None,
    weather_override: str | None = None,
    dirt_override: str | None = None,
    camera_distance_override: str | None = None,
    seed_override: str | int | None = None,
    aya_look_override: str | None = None,
    enemy_kind_override: str | None = None,
    enemy_look_override: str | None = None,
    enemy_looks_override: dict[str, str] | str | None = None,
) -> dict[str, Any]:
    """Apply Colab/CLI overrides, then wire beats for the chosen connect mode."""
    out = copy.deepcopy(ep)
    render = dict(out.get("render") or {})
    prefetch: list[str] = []
    _collect_extra_lora_keys(out, prefetch)
    if prefetch:
        render["lora_prefetch"] = prefetch
    if connect_override not in (None, ""):
        render["connect"] = canonical_connect(connect_override)
    if end_connect_override not in (None, ""):
        render["end_connect"] = canonical_end_connect(end_connect_override)
    if camera_pack_override not in (None, ""):
        render["camera_pack"] = canonical_camera(camera_pack_override)
    if preset_override not in (None, ""):
        lookup = canonical_preset(preset_override)
        render["preset"] = lookup if lookup in PRESETS else preset_override
    if story_override not in (None, ""):
        render["story"] = canonical_story(story_override) or story_override
    if combat_override not in (None, ""):
        render["combat"] = canonical_combat(combat_override) or combat_override
    if missionlg_override not in (None, ""):
        render["missionlg"] = canonical_missionlg(missionlg_override) or missionlg_override
    if messyblow_override not in (None, ""):
        render["messyblow"] = canonical_messyblow(messyblow_override) or messyblow_override
    if closeup_override not in (None, ""):
        render["closeup"] = canonical_closeup(closeup_override) or closeup_override
    if invite_pose_override not in (None, ""):
        render["invite_pose"] = canonical_invite_pose(invite_pose_override) or invite_pose_override
    if checkpoint_override not in (None, ""):
        render["checkpoint"] = canonical_checkpoint(checkpoint_override) or checkpoint_override
    if toilet_override not in (None, ""):
        render["toilet"] = canonical_toilet(toilet_override) or toilet_override
    if gin_override not in (None, ""):
        render["gin"] = canonical_gin(gin_override) or gin_override
    if tsuno_override not in (None, ""):
        render["tsuno"] = canonical_tsuno(tsuno_override) or tsuno_override
    if dog_override not in (None, ""):
        render["dog"] = canonical_dog(dog_override) or dog_override
    if species_override not in (None, ""):
        render["species"] = canonical_species(species_override) or species_override
    if appear_override not in (None, ""):
        render["appear"] = parse_appear(appear_override)
    if scenes_override not in (None, ""):
        render["scenes"] = scenes_to_choices(episode_scenes(out, scenes_override))
    if rei_mast_override not in (None, ""):
        render["rei_mast"] = canonical_rei_mast(rei_mast_override) or rei_mast_override
    if rei_toilet_override not in (None, ""):
        render["rei_toilet"] = canonical_rei_toilet(rei_toilet_override) or rei_toilet_override
    if rei_beast_override not in (None, ""):
        render["rei_beast"] = canonical_rei_beast(rei_beast_override) or rei_beast_override
    if rei_moth_override not in (None, ""):
        render["rei_moth"] = canonical_rei_moth(rei_moth_override) or rei_moth_override
    if rei_attack_override not in (None, ""):
        render["rei_attack"] = canonical_rei_attack(rei_attack_override) or rei_attack_override
    if rei_kiss_override not in (None, ""):
        render["rei_kiss"] = canonical_rei_kiss(rei_kiss_override) or rei_kiss_override
    if rei_oral_override not in (None, ""):
        render["rei_oral"] = canonical_rei_oral(rei_oral_override) or rei_oral_override
    if rei_pose_override not in (None, ""):
        render["rei_pose"] = canonical_rei_pose(rei_pose_override) or rei_pose_override
    if place_override not in (None, ""):
        place_key = canonical_place(place_override)
        if not place_key:
            raise EpisodeError(f"unknown place {place_override}")
        render["place"] = place_key
    if time_override not in (None, ""):
        time_key = canonical_time(time_override)
        if not time_key:
            raise EpisodeError(f"unknown time {time_override}")
        render["time"] = time_key
    if weather_override not in (None, ""):
        weather_key = canonical_weather(weather_override)
        if not weather_key:
            raise EpisodeError(f"unknown weather {weather_override}")
        render["weather"] = weather_key
    if dirt_override not in (None, ""):
        dirt_key = canonical_dirt(dirt_override)
        if not dirt_key:
            raise EpisodeError(f"unknown dirt {dirt_override}")
        render["dirt"] = dirt_key
    if camera_distance_override not in (None, ""):
        distance_key = canonical_camera_distance(camera_distance_override)
        if not distance_key:
            raise EpisodeError(f"unknown camera distance {camera_distance_override}")
        render["camera_distance"] = distance_key
    if seed_override not in (None, ""):
        try:
            render["seed"] = int(str(seed_override).strip())
        except ValueError as exc:
            raise EpisodeError(f"seed must be an integer, got {seed_override}") from exc
    if aya_look_override not in (None, ""):
        aya_look = canonical_look(aya_look_override)
        if not aya_look:
            raise EpisodeError(f"unknown look {aya_look_override}")
        render["aya_look"] = aya_look
    if enemy_kind_override not in (None, ""):
        enemy_kind = canonical_enemy_kind(enemy_kind_override)
        if not enemy_kind:
            raise EpisodeError(f"unknown enemy kind {enemy_kind_override}")
        render["enemy_kind"] = enemy_kind
    if enemy_look_override not in (None, ""):
        enemy_look = canonical_look(enemy_look_override)
        if not enemy_look:
            raise EpisodeError(f"unknown enemy look {enemy_look_override}")
        render["enemy_look"] = enemy_look
    if enemy_looks_override not in (None, "", {}):
        render["enemy_looks"] = _parse_enemy_looks(enemy_looks_override)
    appearance = parse_appearance(appearance_override)
    if appearance:
        render["appearance"] = appearance
    surface_dirt = dirt_phrase_for(
        canonical_place(str(render.get("place") or "")) or "hospital",
        canonical_dirt(str(render.get("dirt") or "")) or "place",
    )
    if surface_dirt:
        app = dict(render.get("appearance") or {})
        aya = dict(app.get("aya") or {})
        if not str(aya.get("dirt") or "").strip():
            aya["dirt"] = surface_dirt
            app["aya"] = aya
            render["appearance"] = app
    _wire_look_choices(render)
    _merge_ride_fork(render, bent=ride_bent_override, column=ride_column_override)
    out["render"] = render
    if _has_story_overlays(out):
        out = apply_story_route(out, story=story_override, scenes=None)
    else:
        out = apply_combat_route(out)
    out = apply_invite_pose(out, pose=invite_pose_override)
    out = apply_toilet_route(out, toilet=toilet_override)
    out = apply_optional_events(
        out,
        gin=None,
        tsuno=None,
        dog=dog_override,
        species=species_override,
    )
    out = _apply_embrace_tsuno(out)
    out = apply_ride_foot_style(out)
    out = apply_appear_route(out, appear=None)
    out = apply_rei_escape_route(
        out,
        mast=rei_mast_override,
        toilet=rei_toilet_override,
        beast=rei_beast_override,
        moth=rei_moth_override,
        attack=rei_attack_override,
        kiss=rei_kiss_override,
        oral=rei_oral_override,
        pose=rei_pose_override,
    )
    out = apply_default_loco(out)
    out = insert_presence_beats(out)
    out = apply_connect_mode(out)
    out = _honor_beat_connect(out)
    out = apply_end_connect(out, end_connect=end_connect_override)
    out = apply_look_triggers(keep_chain_cast(out))
    out = apply_appearance(out)
    if canonical_enemy_kind(str((out.get("render") or {}).get("enemy_kind") or "")) == "human":
        out = apply_human_skin(out)
    return apply_cast_voices(apply_card_loras(apply_pose_notes(out)))


def gpu_index_map(ep: dict[str, Any]) -> dict[str, int]:
    """GPU beat order, skipping ui. Adjacent T2V shots rotate camera angles with this index."""
    out: dict[str, int] = {}
    i = 0
    for beat in ep.get("beats") or []:
        if isinstance(beat, dict) and beat_renders(beat):
            bid = str(beat.get("id") or "")
            if bid:
                out[bid] = i
                i += 1
    return out


def camera_angle(pack_name: str, gpu_index: int) -> str:
    pack = CAMERA_PACKS[canonical_camera(pack_name)]
    angles = pack["angles"]
    return str(angles[int(gpu_index) % len(angles)])


# Per-beat opt-out: keep beat.camera only. Hospital toilet must not inherit the corridor doorway.
AUTHORED_CAMERA_PACKS = frozenset({"", "none", "off", "authored", "beat"})


def resolve_beat_camera_pack(
    ep: dict[str, Any],
    beat: dict[str, Any] | None = None,
    override: str | None = None,
) -> str:
    """Episode/Colab pack, unless this beat opts out (toilet stall stays on the bowl)."""
    if isinstance(beat, dict) and "camera_pack" in beat:
        raw = str(beat.get("camera_pack") or "").strip().lower()
        if raw in AUTHORED_CAMERA_PACKS:
            return ""
        return canonical_camera(str(beat.get("camera_pack") or ""))
    if override not in (None, ""):
        return canonical_camera(override)
    return episode_camera_pack(ep)


def beat_loco(beat: dict[str, Any]) -> str:
    return str((beat or {}).get("loco") or "").strip().lower()


def _planted_camera_text(text: str) -> str:
    """Drop walk-track and doorway bait that spawns giant extra women during sex/toilet."""
    out = str(text or "")
    out = re.sub(r"Adults move LEFT or RIGHT\.?\s*", "", out)
    out = re.sub(
        r"The lit doorway sits at the RIGHT edge of the frame\.?\s*",
        "",
        out,
        flags=re.I,
    )
    out = re.sub(r"\bhorizontal track only\b", "camera holds", out, flags=re.I)
    out = re.sub(r"\btracks? left and right\b", "holds", out, flags=re.I)
    return re.sub(r"\s{2,}", " ", out).strip()


def _hospital_camera_text(
    cam: str,
    *,
    sideride: bool,
    face_pair: bool = False,
    authored_medium: bool = False,
) -> str:
    """Ward shots keep the opening size. A side-scroll track reads as a push-in on a kiss.

    Self Anal Finger keeps the authored medium of the buttocks. A feet lock widens that card shot.
    """
    out = cam
    if sideride:
        out = re.sub(r"\s*from directly above\b", "", out, flags=re.I)
    out = out.replace(
        "at hip-to-shoulder height",
        "far back, wide full-body, open floor past the tips of both feet",
    )
    out = re.sub(r"\bTight on\b", "Wide on", out)
    out = re.sub(r"\bstanding close\b", "standing full body, camera far back", out, flags=re.I)
    out = re.sub(
        r"wide at (?:hip|chest) height|at (?:shoulder|desk|hip|chest) height",
        "far back, wide, head to toes, open floor past the feet",
        out,
        flags=re.I,
    )
    out = re.sub(r"a half-step closer,?\s*", "", out, flags=re.I)
    out = _HOSPITAL_TRACK_RE.sub(
        "The camera stays in the side plane. The camera distance stays fixed. The adults stay the same size.",
        out,
    )
    out = _HOSPITAL_NEG_CAM_RE.sub("The camera distance stays fixed.", out)
    out = re.sub(r"\bhorizontal track only\b", "same camera distance", out, flags=re.I)
    out = re.sub(r"\bslight horizontal track\b", "same camera distance", out, flags=re.I)
    out = re.sub(
        r"camera holds then tracks left and right",
        "camera distance stays fixed",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"further back so more floor shows,?\s*",
        "far back, open floor past the feet, ",
        out,
        flags=re.I,
    )
    # Face-pair shots name their own frame. A whole-take feet lock would hide the knees-up kiss.
    # The anal-finger card names a medium of the buttocks. The same feet lock hides the anus.
    if not face_pair and not authored_medium:
        if not out.lower().startswith("wide full-body"):
            out = HOSPITAL_FAR_LEAD + " " + out
        if "both heads and all four feet" not in out.lower():
            out = out.rstrip(".").strip() + ". " + HOSPITAL_FRAME_HOLD
    return re.sub(r"\s{2,}", " ", out).strip()


def _is_final_footage_beat(ep: dict[str, Any], beat: dict[str, Any]) -> bool:
    """True only for the last non-ui beat. Mid walks must not wear the exit doorway."""
    last_id = ""
    for item in ep.get("beats") or []:
        if isinstance(item, dict) and not is_ui_beat(item):
            last_id = str(item.get("id") or "")
    return bool(last_id) and last_id == str(beat.get("id") or "")


def _strip_exit_doorway(text: str) -> str:
    out = str(text or "")
    out = out.replace(
        "a lit open doorway at adult height as the exit",
        "the corridor continues past the right edge",
    )
    out = out.replace("The lit doorway sits at the RIGHT edge of the frame. ", "The corridor continues past the RIGHT edge. ")
    out = out.replace("doorway at the RIGHT edge, ", "corridor continuing past the RIGHT edge, ")
    out = out.replace("doorway at the RIGHT edge", "corridor continuing past the RIGHT edge")
    return out


def _camera_distance_skips(beat: dict[str, Any]) -> bool:
    """Oral and facial beats keep their authored face distance."""
    bid = str(beat.get("id") or "")
    if beat.get("facial") or bid.endswith("-facial") or bid.endswith("-oral") or bid.endswith("-mouth"):
        return True
    keys = {key for key, _strength in extra_lora_entries(beat)}
    return bool(keys & {"blowjob", "cumfacial", "cumshot"})


def _distance_lock(ep: dict[str, Any], beat: dict[str, Any]) -> str:
    distance = canonical_camera_distance(str((ep.get("render") or {}).get("camera_distance") or "")) or "side"
    if distance == "side" or _camera_distance_skips(beat):
        return ""
    return str((CAMERA_DISTANCE_MODES.get(distance) or {}).get("lock") or "").strip().rstrip(".")


def _place_swaps(spec: dict[str, Any]) -> list[tuple[str, str]]:
    wall = str(spec["wall"])
    floor = str(spec["floor"])
    room = str(spec["room"])
    bed = str(spec["bed"])
    edge = str(spec["edge"])
    path = str(spec["path"])
    junction = str(spec["junction"])
    light = str(spec["light"])
    ambience = str(spec["ambience"])
    fixture = str(spec["fixture"])
    return [
        ("edge of the soil bed", edge),
        ("soil bed", bed),
        ("far long edge nearest the window", edge),
        ("far long edge of the mattress", edge),
        ("cracked stained grey linoleum", floor),
        ("beige walls", f"{wall}s"),
        ("fluorescent tubes", light),
        ("fluorescent tube", light),
        ("filthy porcelain western toilet", fixture),
        ("stained white porcelain toilet", fixture),
        ("porcelain western toilet", fixture),
        ("porcelain toilet seat", f"{fixture} seat"),
        ("porcelain toilet", fixture),
        ("western toilet bowl", f"{fixture} bowl"),
        ("the porcelain bowl", "the toilet bowl"),
        ("porcelain seat", "toilet seat"),
        ("into the tile floor", f"into the {floor}"),
        ("stained mattress", bed),
        ("iron single bed", bed),
        ("iron bed", bed),
        ("the bed frame", f"the {bed}"),
        ("bed frame", bed),
        ("the bed", f"the {bed}"),
        ("the mattress", f"the {bed}"),
        ("cracked linoleum", floor),
        ("grey linoleum", floor),
        ("filthy western stall", room),
        ("this same stall", f"this same {room}"),
        ("toilet stall", room),
        ("the filthy stall", f"the {room}"),
        ("the stall", f"the {room}"),
        ("STALL DOOR", f"{room.upper()} DOOR"),
        ("grey wall", wall),
        ("street corner wall", wall),
        ("corridor wall", wall),
        ("hospital wall", wall),
        ("T-junction", junction),
        ("old hospital corridor", path),
        ("hospital corridor", path),
        ("the corridor continues", f"the {path} continues"),
        ("the corridor", f"the {path}"),
        ("corridor", path),
        ("Corridor", path[:1].upper() + path[1:]),
        ("old hospital basement", room),
        ("hospital basement", room),
        ("basement room", room),
        ("sickroom", room),
        ("Fluorescent buzz", ambience[:1].upper() + ambience[1:]),
        ("fluorescent buzz", ambience),
        ("hospital fluorescent light", light),
        ("linoleum", floor),
        ("Linoleum", floor[:1].upper() + floor[1:]),
        ("mattress", bed),
        ("fluorescent", light),
    ]


_SURFACE_ENV_RE = re.compile(r"(environment:\n)(.*?)(\n\nintegrated_multimodal_description:\n)", re.S)
_SURFACE_FIXTURE_WORDS = ("toilet", "bowl", "seat", "tank", "pitcher", "plant-flesh", "squat", "pan", "vine", "sap", "toy")
_SURFACE_ROOM_WORDS = (
    "fictional", "no clocks", "readable", "fully nude", "every adult", "plaster", "fluorescent", "dado",
    "hospital toilet", "hospital stall",
)
# Naming a sign, poster, screen, badge, flag, or television makes one appear on an open horizon.
_SURFACE_ENV_TAIL = (
    "Every adult in frame is fully nude. Every adult is normal adult human height. Nobody is giant. "
    "Adults only in frame."
)


def _surface_dirt_noun(spec: dict[str, Any]) -> str:
    return str((DIRT_MODES.get(str(spec.get("dirt") or "hospital")) or {}).get("noun") or "grimy brown dust")


def _surface_decor(spec: dict[str, Any], *, night: bool) -> list[tuple[str, str]]:
    """Ward decor and grime outside the ward. Regex pairs, applied before the noun swaps."""
    ambience = str(spec["ambience"])
    dirt = _surface_dirt_noun(spec)
    pairs = [
        (r"\s*,?\s*a purple fluorescent wash", ""),
        (r"\bflickering broken\s+", ""),
        (r"\b[Cc]rumbling\s+", ""),
        (r"\b[Pp]eeling (?=(?:beige |cream )?(?:walls?\b|plaster|paint|street|door|cracked))", ""),
        (r"\brusted (?=(?:dark |iron |metal )?(?:rails?\b|handrail|sink|single|bed|iron|door|frame|pipe|corridor))", ""),
        (r"\b[Cc]racked stained\s+", ""),
        (r"\bwater stains,?\s*", ""),
        (r"\brubber doors hanging loose,?\s*", ""),
        (r"\b[Dd]erelict\s+", ""),
        (r"\bHVAC fading\b", ambience),
        (r"\bHVAC\b", ambience),
        (r"\bdistant drip\b", ambience),
        (r"\bLinoleum scrape\b", "A scrape on the ground"),
        (r"head would hit the corridor tubes if she stood straight", "taller than a doorframe"),
        (r"(?:head )?ducked under the tubes", "head ducked low"),
        (r"\bunder the tubes\b", "low"),
        (r"Thick extra-viscous sticky grimy brown hospital dirt", dirt[:1].upper() + dirt[1:]),
        (r"Extra-viscous sticky grimy brown hospital dirt", dirt[:1].upper() + dirt[1:]),
        (r"Brown hospital dirt", dirt[:1].upper() + dirt[1:]),
        (r"(?i)thick extra-viscous sticky grimy brown hospital dirt", dirt),
        (r"(?i)extra-viscous sticky grimy brown hospital dirt", dirt),
        (r"(?i)grimy brown hospital dirt", dirt),
        (r"(?i)brown hospital dirt", dirt),
        (r"(?i)\bhospital dirt\b", dirt),
        (r"\bthe tiles\b", f"the {spec['floor']}"),
        (r"\btiles\b", str(spec["floor"])),
        (r"\bporcelain\s+", ""),
    ]
    if not night:
        pairs += [
            (r"\ba dark far end\b", "the far end"),
            (r"\bdark (?=corridor)", ""),
        ]
    return pairs


def _surface_env(spec: dict[str, Any], original: str) -> str:
    """Rebuild from this place's env. A toilet beat also keeps the fixture sentences the act needs.

    The bed uses the same env. The sky stays inside that env. A second blue-sky sentence is not added.
    """
    low = original.lower()
    sentences = [s.strip() for s in re.split(r"(?<=\.)\s+", original) if s.strip()]
    kept: list[str] = []
    if "toilet" in low or "squat pan" in low or " stall" in low:
        kept = [
            s for s in sentences
            if any(w in s.lower() for w in _SURFACE_FIXTURE_WORDS)
            and not any(w in s.lower() for w in _SURFACE_ROOM_WORDS)
        ]
    base = str(spec.get("env") or "").strip()
    if not base:
        base = str(spec.get("rest") or spec.get("priv") or "").strip()
    seen: list[str] = []
    for s in kept:
        line = s if s.endswith(".") else s + "."
        if line not in seen:
            seen.append(line)
    parts = [base.rstrip(".") + "."] if base else []
    parts.extend(seen)
    light = str(spec.get("light") or "").strip()
    ambience = str(spec.get("ambience") or "").strip()
    # v1.0 shifts toward blue light and a wandering camera when the place is unnamed.
    if light:
        parts.append(f"The light in this place stays {light} for the whole clip.")
    if ambience:
        parts.append(f"The sound of this place is {ambience}.")
    parts.append(_SURFACE_ENV_TAIL)
    return " ".join(parts)


def _rewrite_surface_chunk(spec: dict[str, Any], text: str, *, night: bool) -> str:
    """Swap ward nouns, then drop leftover ward grime. The place env is not passed in."""
    out = text
    for old, new in _place_swaps(spec):
        out = out.replace(old, new)
    for pattern, repl in _surface_decor(spec, night=night):
        out = re.sub(pattern, repl, out)
    return re.sub(r"\b[Hh]ospital\s+", "", out)


def _rewrite_surface_residue(spec: dict[str, Any], text: str, *, night: bool) -> str:
    """Leave the place env untouched. porcelain, water stains, tiles, and crumbling stay in that sentence."""
    owned = str(spec.get("env") or "").strip().rstrip(".")
    owned_sentence = f"{owned}." if owned else ""
    if owned_sentence and owned_sentence in text:
        head, _, tail = text.partition(owned_sentence)
        return (
            _rewrite_surface_chunk(spec, head, night=night)
            + owned_sentence
            + _rewrite_surface_chunk(spec, tail, night=night)
        )
    return _rewrite_surface_chunk(spec, text, night=night)


def surface_is_ward(ep: dict[str, Any]) -> bool:
    return (canonical_place(str((ep.get("render") or {}).get("place") or "")) or "hospital") == "hospital"


def apply_prompt_surface(ep: dict[str, Any], text: str) -> str:
    """Hospital night with no weather is unchanged. Elsewhere the act clauses are already chosen."""
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return text
    render = ep.get("render") or {}
    place = canonical_place(str(render.get("place") or "")) or "hospital"
    time_key = canonical_time(str(render.get("time") or "")) or "night"
    weather = canonical_weather(str(render.get("weather") or "")) or "off"
    if place == "hospital" and time_key == "night" and weather == "off":
        return text
    spec = PLACE_MODES[place]
    night = time_key == "night"
    out = text
    if place != "hospital":
        found = _SURFACE_ENV_RE.search(out)
        if found:
            out = out[: found.start(2)] + _surface_env(spec, found.group(2)) + out[found.end(2):]
        out = _rewrite_surface_residue(spec, out, night=night)
    elif not night:
        # Day on the ward keeps the rooms. Night-only tubes and a dark far end fight the daylight sentence.
        def _day_ward_env(match: re.Match[str]) -> str:
            block = match.group(2)
            block = block.replace("flickering broken fluorescent tubes", "daylight from the windows")
            block = block.replace("a dark far end", "the far end")
            return match.group(1) + block + match.group(3)

        out = _SURFACE_ENV_RE.sub(_day_ward_env, out, count=1)
    if not night:
        out = re.sub(r"\s+at night\b", "", out)
    bits: list[str] = []
    time_spec = TIME_MODES[time_key]
    if night:
        if place != "hospital":
            bits.append(str(time_spec.get("away") or ""))
    else:
        bits.append(str(time_spec.get("sentence") or ""))
    bits.append(str((WEATHER_MODES.get(weather) or {}).get("sentence") or ""))
    bits = [b for b in bits if b]
    if bits:
        needle = "\n\nintegrated_multimodal_description:\n"
        if needle in out:
            out = out.replace(needle, " " + " ".join(bits) + needle, 1)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([,.])", r"\1", out)
    return out


def camera_line(
    ep: dict[str, Any],
    beat: dict[str, Any],
    *,
    pack_name: str = "",
    gpu_index: int = 0,
    rotate: bool = True,
) -> str:
    """Pack lock + rotating angle (T2V) or a held camera (I2V chain/landing). Empty pack keeps beat.camera."""
    authored = str(beat.get("camera") or "").strip().rstrip(".")
    planted = beat_loco(beat) == "planted"
    if planted:
        authored = _planted_camera_text(authored).rstrip(".")
    # A side-scroller pack widens a facial back to feet. The close arc stays the authored camera.
    if beat.get("facial"):
        return authored
    if not pack_name:
        return authored
    key = canonical_camera(pack_name)
    if key not in CAMERA_PACKS:
        raise EpisodeError(f"unknown camera_pack {pack_name}")
    spec = CAMERA_PACKS[key]
    if planted and spec.get("planted_lock"):
        lock = str(spec["planted_lock"]).strip().rstrip(".")
        distance_lock = _distance_lock(ep, beat)
        if distance_lock:
            lock = distance_lock
        if str(beat.get("id") or "") in GIN_STILL_IDS or _nongin_rib_ride(beat):
            # "Nobody walks" and "not a step" get drawn as a walk. Rib seats name their own hold.
            lock = lock.replace("A hip thrust is in place, not a step. ", "")
        if str(beat.get("id") or "") in GIN_STILL_IDS:
            lock = lock.replace("Nobody walks. Nobody relocates. ", "")
            lock = lock.replace("No track, no pan, no scroll. ", "")
    else:
        lock = str(spec["lock"]).strip().rstrip(".")
        distance_lock = _distance_lock(ep, beat)
        if distance_lock:
            lock = distance_lock
    # The exit doorway on a mid-episode walk reads as the mission end, so the next scene cannot continue.
    if not planted and not _is_final_footage_beat(ep, beat):
        lock = _strip_exit_doorway(lock)
    parts = [lock + "."]
    if rotate and not planted:
        angle = camera_angle(key, gpu_index).strip().rstrip(".")
        if not _is_final_footage_beat(ep, beat):
            angle = _strip_exit_doorway(angle)
        parts.append("This shot: " + angle + ".")
    else:
        parts.append("The camera stays in this setup from the first frame to the last.")
    if authored:
        parts.append("Blocking: " + authored + ".")
    return " ".join(parts)


def beat_props(ep: dict[str, Any], beat: dict[str, Any]) -> list[str]:
    """Prop keys locked into this beat's prompt: the explicit list, else keys named in the beat text.

    Never every prop: the first render put the firewood truck into the barbershop and the noren shot
    because `props` was injected into all nine prompts.
    """
    props = ep.get("props") or {}
    if "props" in beat:
        return [str(k) for k in (beat.get("props") or []) if str(k) in props]
    text = " ".join(str(beat.get(k) or "") for k in ("action", "camera", "place")).lower()
    return [k for k in props if re.search(rf"\b{re.escape(str(k).lower())}s?\b", text)]


def beat_window(ep: dict[str, Any], beat: dict[str, Any]) -> tuple[float, float]:
    """(start, seconds) of the raw clip that reaches the final cut."""
    if is_ui_beat(beat):
        return 0.0, float(beat.get("seconds") or UI_SECONDS[0])
    trim = beat.get("trim") or {}
    start = float(trim.get("start") or 0.0)
    seconds = float(trim.get("seconds") or 0.0) or max(0.0, clip_seconds(ep) - start)
    return start, seconds


def card_seconds(ep: dict[str, Any]) -> dict[str, float]:
    cards = ep.get("cards") or {}
    fail = cards.get("fail") or {}
    return {
        "title": float(cards.get("title_seconds") or CARD_TITLE_S) if cards.get("title", True) else 0.0,
        "fail": float(fail.get("seconds") or 3.2) if fail else 0.0,
        "end": float(cards.get("end_seconds") or CARD_END_S) if cards.get("end", True) else 0.0,
    }


def expected_duration(ep: dict[str, Any]) -> float:
    """Planned final length (nominal clip length for untrimmed beats)."""
    cs = card_seconds(ep)
    durs: list[float] = []
    if cs["title"]:
        durs.append(cs["title"])
    durs.extend(beat_window(ep, b)[1] for b in ep.get("beats") or [])
    if cs["fail"]:
        durs.append(cs["fail"])
    if cs["end"]:
        durs.append(cs["end"])
    cfg = ep.get("stitch") or {}
    return expected_stitch_duration(durs, transition=str(cfg.get("transition") or "xfade"), xfade_s=float(cfg.get("xfade_s", 0.35)))


def subtitle_windows(speech: list[dict[str, Any]], seconds: float, *, lead: float = 0.3, gap: float = 0.15) -> list[tuple[float, float]]:
    """When each spoken line is on screen. Even split of the window unless `at`/`until` are authored."""
    n = len(speech)
    if not n or seconds <= 0:
        return []
    seg = max(0.5, (seconds - lead) / n)
    out: list[tuple[float, float]] = []
    for i, item in enumerate(speech):
        a = float(item.get("at", lead + i * seg))
        b = float(item.get("until", a + seg - gap))
        out.append((max(0.0, min(a, seconds)), max(0.0, min(b, seconds))))
    return out


def fail_image_rel(ep: dict[str, Any]) -> str:
    """Path of an authored fail-card image, or "" when it is the last frame / plain."""
    fail = (ep.get("cards") or {}).get("fail") or {}
    img = str(fail.get("image") or "last-frame")
    return "" if img in ("last-frame", "") else img


def episode_assets(ep: dict[str, Any]) -> list[str]:
    """Relative paths the episode needs on disk (stills, cast refs, card images)."""
    rels: list[str] = []
    for beat in ep.get("beats") or []:
        if beat.get("still"):
            rels.append(str(beat["still"]))
    for c in (ep.get("cast") or {}).values():
        if isinstance(c, dict) and c.get("ref_still"):
            rels.append(str(c["ref_still"]))
    cards = ep.get("cards") or {}
    for key in ("title_image", "end_image"):
        if cards.get(key):
            rels.append(str(cards[key]))
    if fail_image_rel(ep):
        rels.append(fail_image_rel(ep))
    out: list[str] = []
    for r in rels:
        if r not in out:
            out.append(r)
    return out


def _kana_voice_errors(line: str, where: str, field: str) -> list[str]:
    """Spoken audio is kana inside 「」. Latin/Hangul/Cyrillic in the quote becomes English (or other) TTS."""
    errs: list[str] = []
    if "「" in line or "」" in line:
        errs.append(f"{where}: {field} must not contain 「」 (added automatically)")
    if KANJI_RE.search(line):
        errs.append(f"{where}: {field} must be kana only (H3 misreads kanji): {line}")
    if NON_JP_SPEECH_RE.search(line):
        errs.append(f"{where}: {field} Japanese kana only (no English/other letters): {line}")
    if not KANA_RE.search(line):
        errs.append(f"{where}: {field} must be Japanese kana")
    if len(line) > 26:
        errs.append(f"{where}: {field} too long for one breath (<= 26 chars)")
    return errs


def beat_vocals(beat: dict[str, Any]) -> list[dict[str, Any]]:
    """Lip-sync speech plus pulled-back moans/breaths. Both become 「かな」 on the audio track."""
    out: list[dict[str, Any]] = []
    for key in ("speech", "voices"):
        raw = beat.get(key) or []
        if not isinstance(raw, list):
            continue
        for item in raw:
            if isinstance(item, dict):
                out.append(item)
    return out


def _speech_errors(beat: dict[str, Any], cast: dict[str, Any], where: str, *, window_s: float) -> list[str]:
    errs: list[str] = []
    speech = beat.get("speech") or []
    if not isinstance(speech, list):
        return [f"{where}: speech must be a list"]
    if speech and is_ui_beat(beat):
        errs.append(f"{where}: a ui beat is a frozen frame; it cannot speak")
    if speech and not beat.get("face_visible"):
        errs.append(f"{where}: speech only on beats with face_visible true (H3 lip-sync needs the mouth)")
    if len(speech) > 2:
        errs.append(f"{where}: at most 2 spoken lines per 10s beat")
    for i, item in enumerate(speech):
        if not isinstance(item, dict) or not item.get("who") or not item.get("line"):
            errs.append(f"{where}: speech[{i}] needs who + line")
            continue
        who = str(item["who"])
        line = str(item["line"]).strip()
        if who not in (beat.get("cast") or []):
            errs.append(f"{where}: speaker {who} is not in this beat's cast")
        if who not in cast:
            errs.append(f"{where}: speaker {who} is not in cast")
        errs.extend(_kana_voice_errors(line, where, f"speech[{i}]"))
        text = str(item.get("text") or "")
        if text and (len(text) > 30 or not CJK_RE.search(text) or NON_JP_SPEECH_RE.search(text)):
            errs.append(f"{where}: speech[{i}].text is the subtitle: Japanese, <= 30 chars")
        try:
            at = float(item["at"]) if "at" in item else None
            until = float(item["until"]) if "until" in item else None
            if at is not None and (at < 0 or at >= window_s):
                errs.append(f"{where}: speech[{i}].at must be inside the beat window (0-{window_s:g}s)")
            if until is not None and (until <= (at or 0.0) or until > window_s + 0.01):
                errs.append(f"{where}: speech[{i}].until must be after at and inside the beat window")
        except (TypeError, ValueError):
            errs.append(f"{where}: speech[{i}].at/until must be seconds")
    return errs


def _voices_errors(beat: dict[str, Any], cast: dict[str, Any], where: str) -> list[str]:
    """Moans/breaths for pulled-back cameras. No face close-up. Still Japanese kana only."""
    raw = beat.get("voices", [])
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        return [f"{where}: voices must be a list"]
    errs: list[str] = []
    if is_ui_beat(beat):
        errs.append(f"{where}: a ui beat is a frozen frame; it cannot voice")
    if len(raw) > 4:
        errs.append(f"{where}: at most 4 voiced breaths per beat")
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not item.get("who") or not item.get("line"):
            errs.append(f"{where}: voices[{i}] needs who + line")
            continue
        who = str(item["who"])
        line = str(item["line"]).strip()
        if who not in (beat.get("cast") or []):
            errs.append(f"{where}: voicer {who} is not in this beat's cast")
        if who not in cast:
            errs.append(f"{where}: voicer {who} is not in cast")
        errs.extend(_kana_voice_errors(line, where, f"voices[{i}]"))
    return errs


def _ui_errors(beat: dict[str, Any], where: str) -> list[str]:
    errs: list[str] = []
    try:
        sec = float(beat.get("seconds") or 0.0)
        if sec < UI_SECONDS[0] or sec > UI_SECONDS[1]:
            errs.append(f"{where}: ui beat needs seconds {UI_SECONDS[0]:g}-{UI_SECONDS[1]:g}")
    except (TypeError, ValueError):
        errs.append(f"{where}: seconds must be a number")
    menu = beat.get("menu")
    if not isinstance(menu, dict):
        return errs + [f"{where}: ui beat needs menu {{title, items, selected}}"]
    if not str(menu.get("title") or "").strip():
        errs.append(f"{where}: menu.title missing")
    items = menu.get("items") or []
    if not isinstance(items, list) or not 2 <= len(items) <= 8:
        errs.append(f"{where}: menu.items must list 2-8 entries")
    elif any(not str(x).strip() or len(str(x)) > 12 for x in items):
        errs.append(f"{where}: menu.items entries are 1-12 chars")
    try:
        sel = int(menu.get("selected", 0) or 0)
        if items and not 0 <= sel < len(items):
            errs.append(f"{where}: menu.selected out of range")
    except (TypeError, ValueError):
        errs.append(f"{where}: menu.selected must be an index")
    for key in ("still", "trim", "reuse", "physics", "extra_loras", "trigger", "steps", "sampler", "scheduler", "still_as"):
        if beat.get(key):
            errs.append(f"{where}: ui beat cannot have {key}")
    return errs


def _render_plan_errors(beat: dict[str, Any], where: str) -> list[str]:
    """Per-beat steps/sampler (combat quality). UI beats are rejected in _ui_errors."""
    errs: list[str] = []
    if is_ui_beat(beat):
        return errs
    if beat.get("steps") is not None:
        try:
            s = int(beat["steps"])
            lo, hi = BEAT_STEPS_RANGE
            if s < lo or s > hi:
                errs.append(f"{where}: steps must be {lo}-{hi} (20 OOMs with Larry+combat)")
        except (TypeError, ValueError):
            errs.append(f"{where}: steps must be an integer")
    sampler = beat.get("sampler")
    if sampler and str(sampler) not in SAMPLERS:
        errs.append(f"{where}: sampler must be one of {SAMPLERS}")
    scheduler = beat.get("scheduler")
    if scheduler and str(scheduler) not in SCHEDULERS:
        errs.append(f"{where}: scheduler must be one of {SCHEDULERS}")
    if beat.get("still_as") is not None and str(beat.get("still_as")) not in STILL_AS:
        errs.append(f"{where}: still_as must be one of {STILL_AS}")
    if beat_still_as(beat) in ("last", "both") and not beat.get("still"):
        errs.append(f"{where}: still_as {beat_still_as(beat)} needs a still path")
    return errs


def _trim_errors(ep: dict[str, Any], beat: dict[str, Any], where: str) -> list[str]:
    trim = beat.get("trim")
    if trim is None:
        return []
    if not isinstance(trim, dict):
        return [f"{where}: trim must be {{start, seconds}}"]
    errs: list[str] = []
    try:
        start = float(trim.get("start") or 0.0)
        seconds = float(trim.get("seconds") or 0.0)
    except (TypeError, ValueError):
        return [f"{where}: trim.start/seconds must be numbers"]
    if start < 0:
        errs.append(f"{where}: trim.start must be >= 0")
    if seconds and seconds < MIN_TRIM_S:
        errs.append(f"{where}: trim.seconds must be >= {MIN_TRIM_S:g}s")
    gpu_s = beat_clip_seconds(ep, beat)
    if start + seconds > gpu_s + 0.01:
        errs.append(f"{where}: trim window ends after the {gpu_s:g}s clip")
    if beat_still_as(beat) == "last" and start + seconds < gpu_s - 0.05:
        errs.append(f"{where}: still_as last: trim must include the last frame (the still)")
    return errs


def _fail_card_errors(ep: dict[str, Any]) -> list[str]:
    cards = ep.get("cards") or {}
    fail = cards.get("fail")
    if not fail:
        return []
    if not isinstance(fail, dict):
        return ["cards.fail must be {text, reason, seconds, image}"]
    errs: list[str] = []
    if len(str(fail.get("text") or FAIL_TEXT_DEFAULT)) > 12:
        errs.append("cards.fail.text <= 12 chars")
    if len(str(fail.get("reason") or "")) > 30:
        errs.append("cards.fail.reason <= 30 chars (one deadpan line)")
    try:
        sec = float(fail.get("seconds") or 3.2)
        if sec < CARD_SECONDS[0] or sec > CARD_SECONDS[1]:
            errs.append(f"cards.fail.seconds must be {CARD_SECONDS[0]:g}-{CARD_SECONDS[1]:g}")
    except (TypeError, ValueError):
        errs.append("cards.fail.seconds must be a number")
    beats = [b for b in (ep.get("beats") or []) if isinstance(b, dict)]
    if beats and (beats[-1].get("hud") or {}).get("complete"):
        errs.append("cards.fail: the last beat cannot flash ミッション完了 right before ミッション失敗")
    return errs


def _look_trigger_errors(ep: dict[str, Any]) -> list[str]:
    raw = ep.get("look_triggers")
    if raw is None:
        return []
    if not isinstance(raw, list):
        return ["look_triggers must be a list"]
    cast = ep.get("cast") or {}
    errs: list[str] = []
    for i, trig in enumerate(raw):
        where = f"look_triggers[{i}]"
        if not isinstance(trig, dict):
            errs.append(f"{where} must be an object")
            continue
        who = str(trig.get("who") or "")
        look = str(trig.get("look") or "")
        after = str(trig.get("after") or "").strip()
        if not after:
            errs.append(f"{where}: after missing")
        row = cast.get(who) if isinstance(cast.get(who), dict) else None
        if row is None:
            errs.append(f"{where}: unknown cast id {who}")
            continue
        looks = row.get("looks")
        if not isinstance(looks, dict) or look not in looks or not str(looks.get(look) or "").strip():
            errs.append(f"{where}: cast.{who}.looks.{look} missing")
            continue
        text = str(looks.get(look) or "")
        if CJK_RE.search(text):
            errs.append(f"{where}: cast.{who}.looks.{look} must be English")
        elif STUDIO_I2V_MINOR_RE.search(text) or CAST_UNDERAGE_RE.search(text):
            errs.append(f"{where}: cast.{who}.looks.{look} must describe an adult")
    return errs


def validate_episode(ep: dict[str, Any], *, root: Path | str | None = None) -> list[str]:
    if _has_rei_escape_overlays(ep):
        errs: list[str] = []

        def _check(label: str, **kwargs: Any) -> None:
            try:
                resolved = resolve_episode_options(ep, **kwargs)
            except EpisodeError as exc:
                errs.append(f"{label}: {exc}")
                return
            for err in validate_episode(resolved, root=root):
                errs.append(f"{label}: {err}")

        _check("rei-default")
        _check("rei-mast-stand", rei_mast="stand")
        _check("rei-mast-back", rei_mast="back")
        _check("rei-toilet-tb", rei_toilet="tb")
        _check("rei-toilet-tc", rei_toilet="tc")
        _check("rei-beast-invite", rei_beast="invite")
        _check("rei-beast-evade", rei_beast="evade")
        _check("rei-moth-mouth", rei_moth="mouth")
        _check("rei-attack-her", rei_attack="her")
        _check("rei-kiss-on", rei_kiss="on")
        _check("rei-oral-her", rei_oral="her")
        _check("rei-oral-rei", rei_oral="rei")
        _check("rei-pose-wall", rei_pose="wall")
        _check("rei-pose-straddle", rei_pose="straddle")
        _check("rei-pose-supine", rei_pose="supine")
        _check(
            "rei-full",
            rei_mast="stand",
            rei_toilet="tc",
            rei_beast="invite",
            rei_moth="mouth",
            rei_attack="her",
            rei_kiss="on",
            rei_oral="her",
            rei_pose="straddle",
        )
        return errs
    if _has_story_overlays(ep):
        errs: list[str] = []

        def _check(label: str, **kwargs: Any) -> None:
            try:
                resolved = resolve_episode_options(ep, **kwargs)
            except EpisodeError as exc:
                errs.append(f"{label}: {exc}")
                return
            for err in validate_episode(resolved, root=root):
                errs.append(f"{label}: {err}")

        for key in STORY_MODES:
            _check(f"story-{key}", story=key)
        for pose in INVITE_POSE_MODES:
            _check(f"invite-pose-{pose}", story="invite", pose=pose)
        for toilet in TOILET_MODES:
            if toilet == "off":
                continue
            _check(f"toilet-{toilet}", story="accept", toilet=toilet)
        try:
            resolve_episode_options(ep, appear="none")
            errs.append("appear-none: expected EpisodeError (at least one encounter must stay on)")
        except EpisodeError as exc:
            if "at least one encounter" not in str(exc):
                errs.append(f"appear-none: {exc}")
        try:
            resolve_episode_options(ep, story="accept", toilet="pee", appear="none")
            errs.append("appear-none-toilet: expected EpisodeError (at least one encounter must stay on)")
        except EpisodeError as exc:
            if "at least one encounter" not in str(exc):
                errs.append(f"appear-none-toilet: {exc}")
        for story in STORY_MODES:
            for enc in HOSPITAL_ENCOUNTERS:
                skip = {name: name != enc for name in HOSPITAL_ENCOUNTERS}
                _check(f"story-{story}/skip-{enc}", story=story, appear=skip)
                only = {name: name == enc for name in HOSPITAL_ENCOUNTERS}
                _check(f"story-{story}/only-{enc}", story=story, appear=only)
        _check("scenes-miki-evade", story="accept", scenes="miki=evade")
        _check("scenes-shino-invite", story="accept", scenes="shino=invite_all_fours")
        _check("scenes-mixed-ending", story="invite", scenes="shino=evade")
        _check("scenes-fight-ignore", story="fight_win", scenes="miki=evade,rei=accept,kana=invite,shino=evade")
        _check("gin-taken", story="accept", gin="taken")
        _check("gin-fuck", story="accept", gin="fuck")
        _check("gin-invite-doggy", story="invite", gin="invite_doggy")
        _check("tsuno-accept", story="accept", tsuno="accept_stand")
        _check("tsuno-invite", story="invite", tsuno="invite_stand")
        return errs
    if _has_combat_overlays(ep):
        errs: list[str] = []
        for label, mode in (("combat-off", "off"), ("combat-on", "on")):
            resolved = apply_combat_route(ep, combat=mode)
            for err in validate_episode(resolved, root=root):
                errs.append(f"{label}: {err}")
        return errs
    errs: list[str] = []
    if ep.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA}")
    slug = str(ep.get("slug") or "")
    if not SLUG_RE.match(slug):
        errs.append("slug must be lowercase kebab (2-41 chars)")
    if not str(ep.get("title") or "").strip():
        errs.append("title missing")
    if str(ep.get("canvas") or "16:9") not in CANVAS:
        errs.append(f"canvas must be one of {list(CANVAS)}")
    try:
        cs = clip_seconds(ep)
        if cs < 4 or cs > 10:
            errs.append("clip_seconds must be 4-10 (15s OOMs and shrinks the canvas)")
    except (TypeError, ValueError):
        errs.append("clip_seconds must be a number")
    render = ep.get("render") or {}
    preset = canonical_preset(str(render.get("preset") or "fast"))
    if preset not in PRESETS:
        errs.append(f"render.preset must be one of {list(PRESET_CANON)} (aliases: fast/preview=speed, daily=balance)")
    fb = canonical_preset(str(render.get("fallback_preset") or "fast"))
    if fb not in PRESETS:
        errs.append(f"render.fallback_preset must be one of {list(PRESET_CANON)}")
    pack = str(render.get("camera_pack") or "").strip()
    if pack:
        pack_key = canonical_camera(pack)
        if pack_key not in CAMERA_PACKS:
            errs.append(f"render.camera_pack must be one of {list(CAMERA_PACKS)} (add a pack in h3_episode_packs.py)")
    connect = str(render.get("connect") or "").strip()
    if connect:
        connect_key = canonical_connect(connect)
        if connect_key not in CONNECT_MODES:
            errs.append(f"render.connect must be one of {list(CONNECT_MODES)} (add a mode in h3_episode_packs.py)")
    end_connect = str(render.get("end_connect") or "").strip()
    if end_connect:
        end_key = canonical_end_connect(end_connect)
        if end_key not in END_CONNECT_MODES:
            errs.append(f"render.end_connect must be one of {list(END_CONNECT_MODES)}")
    combat = str(render.get("combat") or "").strip()
    if combat:
        combat_key = canonical_combat(combat)
        if combat_key not in COMBAT_MODES:
            errs.append(f"render.combat must be one of {list(COMBAT_MODES)}")
    for flag, canon in (
        ("missionlg", canonical_missionlg),
        ("messyblow", canonical_messyblow),
        ("closeup", canonical_closeup),
    ):
        raw_flag = str(render.get(flag) or "").strip()
        if raw_flag and canon(raw_flag) not in ("off", "on"):
            errs.append(f"render.{flag} must be off or on")
    for flag, canon, registry in (
        ("place", canonical_place, PLACE_MODES),
        ("time", canonical_time, TIME_MODES),
        ("weather", canonical_weather, WEATHER_MODES),
        ("dirt", canonical_dirt, DIRT_MODES),
        ("camera_distance", canonical_camera_distance, CAMERA_DISTANCE_MODES),
        ("enemy_kind", canonical_enemy_kind, ENEMY_KIND_MODES),
        ("aya_look", canonical_look, LOOK_MODES),
        ("enemy_look", canonical_look, LOOK_MODES),
    ):
        raw_flag = str(render.get(flag) or "").strip()
        if raw_flag and canon(raw_flag) not in registry:
            errs.append(f"render.{flag} is unknown")
    story = str(render.get("story") or "").strip()
    if story:
        story_key = canonical_story(story)
        if story_key not in STORY_MODES:
            errs.append(f"render.story must be one of {list(STORY_MODES)}")
    gin = str(render.get("gin") or "").strip()
    if gin:
        gin_key = canonical_gin(gin)
        if gin_key not in GIN_MODES:
            errs.append(f"render.gin must be one of {list(GIN_MODES)}")
    tsuno = str(render.get("tsuno") or "").strip()
    if tsuno:
        tsuno_key = canonical_tsuno(tsuno)
        if tsuno_key not in TSUNO_MODES:
            errs.append(f"render.tsuno must be one of {list(TSUNO_MODES)}")
    dog = str(render.get("dog") or "").strip()
    if dog:
        dog_key = canonical_dog(dog)
        if dog_key not in DOG_MODES:
            errs.append(f"render.dog must be one of {list(DOG_MODES)}")
    species = str(render.get("species") or "").strip()
    if species:
        species_key = canonical_species(species)
        if species_key not in SPECIES_MODES:
            errs.append(f"render.species must be one of {list(SPECIES_MODES)}")
    errs.extend(_checkpoint_errors(ep))
    tone = episode_tone(ep)
    if tone not in TONES:
        errs.append(f"tone must be one of {TONES}")
    if tone == "mundane" and str(ep.get("violence") or "none") != "none":
        errs.append("tone mundane needs violence none (the footage stays ordinary; only the HUD is a crime game)")
    if not str(ep.get("style") or "").strip():
        errs.append("style (English look lock) missing")
    world = ep.get("world") or {}
    if not str(world.get("lock") or "").strip():
        errs.append("world.lock (English environment lock) missing")
    for key, text in (("style", ep.get("style")), ("world.lock", world.get("lock"))):
        if text and CJK_RE.search(str(text)):
            errs.append(f"{key} must be English (Japanese only inside 「」 speech)")
    cast = ep.get("cast") or {}
    if not isinstance(cast, dict) or not cast:
        errs.append("cast must be a non-empty object")
        cast = {}
    for cid, c in cast.items():
        if not isinstance(c, dict):
            errs.append(f"cast.{cid} must be an object")
            continue
        if not str(c.get("lock") or "").strip():
            errs.append(f"cast.{cid}.lock (English identity lock) missing")
        elif CJK_RE.search(str(c["lock"])):
            errs.append(f"cast.{cid}.lock must be English")
        else:
            lock = str(c.get("lock") or "")
            if STUDIO_I2V_MINOR_RE.search(lock) or CAST_UNDERAGE_RE.search(lock):
                errs.append(f"cast.{cid}.lock must describe an adult (no minor age tags)")
        try:
            if int(c.get("age") or 0) < ADULT_AGE_MIN:
                errs.append(f"cast.{cid}.age must be an adult (>= {ADULT_AGE_MIN})")
        except (TypeError, ValueError):
            errs.append(f"cast.{cid}.age must be an integer")
    errs.extend(_look_trigger_errors(ep))
    beats = ep.get("beats") or []
    if not isinstance(beats, list) or not beats:
        errs.append("beats must be a non-empty list")
        beats = []
    if len(beats) > MAX_BEATS:
        errs.append(f"at most {MAX_BEATS} beats")
    props = ep.get("props") or {}
    slug_now = str(ep.get("slug") or "")
    seen: set[str] = set()
    face_beats = 0
    for i, beat in enumerate(beats):
        where = f"beats[{i}]"
        if not isinstance(beat, dict):
            errs.append(f"{where} must be an object")
            continue
        bid = str(beat.get("id") or "")
        if not BEAT_ID_RE.match(bid):
            errs.append(f"{where}: id must look like 01-exit-noren")
        if bid in seen:
            errs.append(f"{where}: duplicate id {bid}")
        seen.add(bid)
        source = beat_source(beat)
        if source not in SOURCES:
            errs.append(f"{where}: source must be one of {SOURCES}")
        if source in ("chain", "ui") and i == 0:
            errs.append(f"{where}: first beat cannot be {source} (nothing before it)")
        if source == "t2v" and beat_still_as(beat) in ("last", "both"):
            errs.append(f"{where}: t2v cannot use still_as last/both (that locks Picture 2 and blocks prompt correction)")
        if beat_still_as(beat) == "last" and i == 0:
            errs.append(f"{where}: first beat cannot be still_as last (nothing to start from; use first or both)")
        if source == "ui" and i > 0 and isinstance(beats[i - 1], dict) and is_ui_beat(beats[i - 1]):
            errs.append(f"{where}: two ui beats in a row (the menu needs footage under it)")
        reuse = str(beat.get("reuse") or "")
        if reuse:
            m = REUSE_RE.match(reuse)
            if not m:
                errs.append(f"{where}: reuse must look like other-slug/01-beat-id")
            elif m.group(1) == slug_now and m.group(2) == bid:
                errs.append(f"{where}: reuse cannot point at itself")
            if source not in ("still", "t2v"):
                errs.append(f"{where}: reuse works with source still or t2v (chain and ui are built here)")
        still = str(beat.get("still") or "")
        if source == "still":
            if not still and not reuse:
                errs.append(f"{where}: source still needs a still path (or reuse)")
            elif still and ("-hud" in Path(still).stem or "hud" in Path(still).parts[:-1]):
                errs.append(f"{where}: HUD-burned stills cannot be first frames: {still}")
            elif still and root is not None and not (Path(root) / still).is_file():
                errs.append(f"{where}: still missing on disk: {still}")
        if source == "ui":
            errs.extend(_ui_errors(beat, where))
        errs.extend(_trim_errors(ep, beat, where))
        window_s = beat_window(ep, beat)[1]
        for cid in beat.get("cast") or []:
            if cid not in cast:
                errs.append(f"{where}: unknown cast id {cid}")
        beat_locks = beat.get("cast_lock")
        if beat_locks is not None:
            if not isinstance(beat_locks, dict):
                errs.append(f"{where}: cast_lock must be an object")
            else:
                shown = {str(cid) for cid in (beat.get("cast") or [])}
                for cid, lock in beat_locks.items():
                    if str(cid) not in shown:
                        errs.append(f"{where}: cast_lock.{cid} is not in this beat's cast")
                    text = str(lock or "")
                    if not text.strip():
                        errs.append(f"{where}: cast_lock.{cid} missing")
                    elif CJK_RE.search(text):
                        errs.append(f"{where}: cast_lock.{cid} must be English")
                    elif STUDIO_I2V_MINOR_RE.search(text) or CAST_UNDERAGE_RE.search(text):
                        errs.append(f"{where}: cast_lock.{cid} must describe an adult")
        if "props" in beat:
            if not isinstance(beat.get("props"), list):
                errs.append(f"{where}: props must be a list of keys from the episode props")
            else:
                for k in beat["props"]:
                    if str(k) not in props:
                        errs.append(f"{where}: unknown prop {k}")
        errs.extend(_extra_lora_errors(beat, where))
        errs.extend(_render_plan_errors(beat, where))
        for key in ("action", "camera"):
            text = str(beat.get(key) or "").strip()
            if not text and source != "ui":
                errs.append(f"{where}: {key} missing")
            elif cjk_outside_quotes(text):
                errs.append(f"{where}: {key} must be English (Japanese only inside 「」)")
            else:
                for quoted in QUOTE_RE.finditer(text):
                    inner = quoted.group(0)[1:-1]
                    if NON_JP_SPEECH_RE.search(inner) or not KANA_RE.search(inner):
                        errs.append(f"{where}: {key} quoted speech must be Japanese kana only")
            if text and SLOWMO_TOKENS_RE.search(text):
                errs.append(f"{where}: {key} names slow motion (H3 draws it even when negated; leave the words out)")
        if "camera_pack" in beat:
            raw_pack = str(beat.get("camera_pack") or "").strip().lower()
            if raw_pack not in AUTHORED_CAMERA_PACKS:
                try:
                    canonical_camera(str(beat.get("camera_pack") or ""))
                except EpisodeError:
                    errs.append(
                        f"{where}: camera_pack must be one of {list(CAMERA_PACKS)} or none"
                    )
        for key in ("sfx", "music", "place", "environment"):
            text = str(beat.get(key) or "")
            if text and CJK_RE.search(text):
                errs.append(f"{where}: {key} must be English")
        if tone == "mundane":
            if beat.get("physics"):
                errs.append(f"{where}: tone mundane forbids physics")
            for key in ("action", "camera", "place"):
                m = ACTION_TOKENS_RE.search(str(beat.get(key) or ""))
                if m:
                    errs.append(f"{where}: tone mundane: do not write set-piece words, not even negated ({key}: {m.group(0)!r})")
        if beat.get("face_visible"):
            face_beats += 1
        errs.extend(_speech_errors(beat, cast, where, window_s=window_s))
        errs.extend(_voices_errors(beat, cast, where))
        if episode_voice(ep) == "japanese" and source != "ui":
            if not any(str(v.get("line") or "").strip() for v in beat_vocals(beat)):
                errs.append(
                    f"{where}: japanese voice needs speech or voices in kana "
                    "(H3 otherwise invents English or other languages)"
                )
        hud = beat.get("hud") or {}
        mission = str(hud.get("mission") or "").strip()
        if not mission:
            errs.append(f"{where}: hud.mission missing")
        elif len(mission) > 24:
            errs.append(f"{where}: hud.mission too long (<= 24 chars)")
        keyword = str(hud.get("mission_keyword") or "")
        if keyword and keyword not in mission:
            errs.append(f"{where}: hud.mission_keyword must be part of hud.mission")
        if len(str(hud.get("hint") or "")) > 16:
            errs.append(f"{where}: hud.hint too long (<= 16 chars)")
        if not isinstance(hud.get("visible", True), bool):
            errs.append(f"{where}: hud.visible must be true or false")
        for key in ("health", "stamina"):
            try:
                v = float(hud.get(key, 1.0))
                if v < 0 or v > 1:
                    errs.append(f"{where}: hud.{key} must be 0-1")
            except (TypeError, ValueError):
                errs.append(f"{where}: hud.{key} must be a number")
        try:
            heat = int(hud.get("heat", 0) or 0)
            if heat < 0 or heat > 5:
                errs.append(f"{where}: hud.heat must be 0-5")
        except (TypeError, ValueError):
            errs.append(f"{where}: hud.heat must be an integer")
    if tone == "mundane" and face_beats > 2:
        errs.append("tone mundane: at most 2 face_visible beats (every new face shot is where the identity drifted)")
    cards = ep.get("cards") or {}
    if cards.get("end", True) and not str(cards.get("disclaimer") or "").strip():
        errs.append("cards.disclaimer required when the end card is on (fictional game notice)")
    for key in ("title_seconds", "end_seconds"):
        if cards.get(key) is not None:
            try:
                v = float(cards[key])
                if v < CARD_SECONDS[0] or v > CARD_SECONDS[1]:
                    errs.append(f"cards.{key} must be {CARD_SECONDS[0]:g}-{CARD_SECONDS[1]:g}")
            except (TypeError, ValueError):
                errs.append(f"cards.{key} must be a number")
    errs.extend(_fail_card_errors(ep))
    stitch_cfg = ep.get("stitch") or {}
    if str(stitch_cfg.get("transition") or "xfade") not in ("xfade", "cut"):
        errs.append("stitch.transition must be xfade or cut")
    if int(stitch_cfg.get("output_height") or 720) not in (720, 1080):
        errs.append("stitch.output_height must be 720 or 1080")
    if root is not None:
        for rel in episode_assets(ep):
            if not (Path(root) / rel).is_file():
                errs.append(f"asset missing on disk: {rel}")
    return errs


# ---------------------------------------------------------------- prompts

def strip_negations(text: str) -> str:
    """Drop negated clauses so 'no blood' does not trip the positive blood check."""
    return NEGATION_RE.sub(" ", text)


def cjk_outside_quotes(text: str) -> bool:
    return bool(CJK_RE.search(QUOTE_RE.sub("", text)))


def forbidden_hits(text: str, *, never: list[str] | None = None) -> list[str]:
    low = text.lower()
    hits: list[str] = []
    for bad in FORBIDDEN_IN_PROMPT:
        if bad.lower() in low:
            hits.append(bad)
    for bad in META_AUDIO_TOKENS:
        if bad in low:
            hits.append(bad)
    for m in IP_TOKENS_RE.finditer(text):
        hits.append(m.group(0))
    positive = strip_negations(text)
    for m in SCREEN_TOKENS_RE.finditer(positive):
        hits.append(m.group(0))
    for m in HARM_TOKENS_RE.finditer(positive):
        hits.append(m.group(0))
    for m in SLOWMO_TOKENS_RE.finditer(text):
        hits.append(m.group(0))
    cleaned = STUDIO_SAFETY_CLAUSE_RE.sub(" ", text)
    for m in STUDIO_I2V_MINOR_RE.finditer(cleaned):
        hits.append(m.group(0))
    for bad in never or []:
        if bad and str(bad).lower() in low:
            hits.append(str(bad))
    out: list[str] = []
    for h in hits:
        if h.lower() not in [o.lower() for o in out]:
            out.append(h)
    return out


_LOOK_DROP_RE = re.compile(r"\b(?:no|never|not|without)\b", re.IGNORECASE)
_LEADING_NEG_RE = re.compile(r"^(?:no|never|not|without)\b", re.IGNORECASE)
_SHAFT_IN_LOOK_RE = re.compile(r"\b(?:shaft|penis|\d+\s*cm)\b", re.IGNORECASE)
_SEX_ACT_RE = re.compile(
    r"pussy|anus|glans|joined at the base|white rope|white goo|lips (?:reach|meet|at) the base|inside the mouth",
    re.IGNORECASE,
)


def _sex_act(beat: dict[str, Any]) -> bool:
    """Sex holds drop the cover face. Walks and the opener keep it."""
    bid = str(beat.get("id") or "")
    if bid in ("01-cover",) or bid.endswith(("-walk", "-out", "-run", "-slip")):
        return False
    return bool(_SEX_ACT_RE.search(str(beat.get("action") or "")))


def _drop_tired(lock: str, beat: dict[str, Any]) -> str:
    text = str(lock or "")
    if not _sex_act(beat):
        return text
    text = text.replace("tired determined expression", "")
    text = re.sub(r",\s*,", ", ", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" ,")
    return text


def _positive_look(lock: str) -> str:
    """Keep the authored look. Drop negated clauses so H3 does not draw the named absence."""
    kept: list[str] = []
    for part in str(lock or "").split(","):
        piece = part.strip().rstrip(".")
        if not piece or _LOOK_DROP_RE.search(piece):
            continue
        kept.append(piece)
    return ", ".join(kept)


def _drop_leading_negations(lock: str) -> str:
    """Drop clauses that start with a negation. A mixed clause keeps its positive count."""
    kept: list[str] = []
    for part in str(lock or "").split(","):
        piece = part.strip().rstrip(".")
        if not piece or _LEADING_NEG_RE.match(piece):
            continue
        kept.append(piece)
    return ", ".join(kept)


_HORN_AYA_FACE = (
    "a lewd pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, "
    "mouth open, thick saliva dripping from the open mouth, affectionate and drowning in pleasure"
)
_HORN_TSUNO_FACE = (
    "a lewd pleasure-drunk happy smile, the single eye half-lidded, mouth open, "
    "thick saliva dripping, affectionate and drowning in pleasure"
)


def _horn_face_beat(beat: dict[str, Any]) -> bool:
    """Horn shots that ask both adults for the lewd pleasure face."""
    if "lewd pleasure-drunk" not in str(beat.get("action") or "").lower():
        return False
    cast = {str(c) for c in (beat.get("cast") or [])}
    return "aya" in cast and "tsuno" in cast


def _paint_horn_lock(lock: str, beat: dict[str, Any], who: str) -> str:
    """Keep the horn pair from resetting to a blank face. Aya loses the cover expression. Tsuno gains the smile."""
    text = str(lock or "")
    if not _horn_face_beat(beat):
        return text
    if who == "aya":
        return text.replace("tired determined expression", _HORN_AYA_FACE)
    if who == "tsuno" and "lewd pleasure-drunk" not in text.lower():
        return text.rstrip(" .") + ", " + _HORN_TSUNO_FACE
    return text


def _look_hold(ep: dict[str, Any], beat: dict[str, Any]) -> str:
    """Repeat the initial character look inside the action so dirt and a shaft do not wash off."""
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return ""
    cast = ep.get("cast") or {}
    locks = beat.get("cast_lock") if isinstance(beat.get("cast_lock"), dict) else {}
    lines: list[str] = []
    shaft_names: list[str] = []
    fade = {str(c) for c in (beat.get("fade_cast") or [])}
    for cid in beat.get("cast") or []:
        row = cast.get(cid) or {}
        name = str(row.get("name_en") or cid).strip() or str(cid)
        lock = _paint_horn_lock(str(locks.get(cid) or row.get("lock") or ""), beat, str(cid))
        positive = _positive_look(lock)
        if positive and "pleasure-drunk" in str(beat.get("action") or "").lower() and "lewd pleasure-drunk" not in positive.lower():
            positive = positive.replace(
                "tired determined expression",
                "a pleasure-drunk happy smile, eyes half-closed, brows knit, cheeks flushed, mouth open, thick saliva dripping from the open mouth",
            )
        positive = _drop_tired(positive, beat)
        if positive:
            lines.append(f"{name}: {positive}.")
        if positive and str(cid) not in fade and _SHAFT_IN_LOOK_RE.search(positive):
            shaft_names.append(name)
    if not lines:
        return ""
    action = str(beat.get("action") or "").lower()
    shaft = ""
    # Cunny frame 0 is a hairless pussy. The grown shaft is written only after jupo.
    if shaft_names and "shaft is gone" not in action and str(beat.get("id") or "") != "04-gin-cunny":
        who = " and ".join(shaft_names)
        shaft = f" {who}'s shaft written in that look stays erect, the same length and the same color, on the groin."
    return (
        "Look that stays for this whole shot: "
        + " ".join(lines)
        + shaft
        + " Dirt, wounds, and slime in that look stay on the skin."
    )


def _cast_block(ep: dict[str, Any], beat: dict[str, Any]) -> str:
    cast = ep.get("cast") or {}
    beat_locks = beat.get("cast_lock") if isinstance(beat.get("cast_lock"), dict) else {}
    lines: list[str] = []
    for cid in beat.get("cast") or []:
        c = cast.get(cid) or {}
        name = str(c.get("name_en") or cid.title())
        lock = _paint_horn_lock(str(beat_locks.get(cid) or c.get("lock") or ""), beat, str(cid))
        lock = _drop_tired(lock, beat).strip().rstrip(".")
        if str(ep.get("slug") or "") == "hospital-exit-adult":
            lock = lock.replace(" with no eyeballs", "").replace(" and no fifth finger", "")
            lock = _drop_leading_negations(lock)
        lines.append(f"{name}: {lock}. Adult, {int(c.get('age') or 0)}.")
    return "\n".join(lines)


def _speech_visual(ep: dict[str, Any], beat: dict[str, Any]) -> str:
    cast = ep.get("cast") or {}
    parts: list[str] = []
    speech_who = {str(item.get("who") or "") for item in (beat.get("speech") or []) if isinstance(item, dict)}
    for item in beat_vocals(beat):
        who = str(item.get("who") or "")
        line = str(item.get("line") or "").strip()
        if not who or not line:
            continue
        name = str((cast.get(who) or {}).get("name_en") or who.title())
        if who in speech_who:
            parts.append(f"{name} speaks with clearly visible mouth movement: 「{line}」.")
        else:
            parts.append(f"{name} voices 「{line}」.")
    return " ".join(parts)


def _speech_audio(ep: dict[str, Any], beat: dict[str, Any]) -> str:
    cast = ep.get("cast") or {}
    parts: list[str] = []
    for item in beat_vocals(beat):
        line = str(item.get("line") or "").strip()
        if not line:
            continue
        c = cast.get(item.get("who")) or {}
        voice = str(c.get("voice") or "natural adult voice")
        parts.append(f"「{line}」 in a {voice}.")
    return " ".join(parts)


ORAL_CAMERA_HOLD = (
    "The camera distance stays fixed for the whole take. "
    "Aya's face and the partner's face stay in frame the whole take. "
    "Aya and the partner each stay in frame from the top of the head to the tips of both feet. "
    "Both heads and all four feet stay inside the frame together."
)
# Gin oral keeps ORAL_CAMERA_HOLD. Other oral shows both faces, then widens again before the join.
ORAL_FACE_HOLD = (
    "They start wide full-body. "
    "While the lips reach the base, both faces stay fully inside the frame. "
    "The partner's whole face stays inside the frame. "
    "The camera stays back enough that both faces stay fully inside. "
    "The camera distance stays fixed. "
    "Aya's face and the partner's face stay in frame the whole take. "
    "The adults stay the same size. "
    "Before the join, the camera sits far back. Wide full-body. "
    "Both adults stay in frame from the top of the head to the tips of both feet. "
    "Both faces stay fully inside that wide frame."
)

RIDE_CAMERA_HOLD = (
    "The camera stays PROFILE side-on. "
    "Wide full-body. The camera sits far back for the whole take. "
    "This wide full-body frame stays locked. "
    "The camera distance stays fixed. The adults stay the same size from the first frame to the last. "
    "Open floor stays past the tips of both feet. "
    "Aya's face and the partner's face stay in frame the whole take. "
    "Both heads and all four feet stay inside the frame together. "
    "The hips lower in that side view. "
    "The upright shaft stays rooted in the groin between the thighs, glans at the top. "
    "The shaft adult's head stays on the RIGHT. Feet keep pointing LEFT. The rider's head stays on the LEFT."
)

PAIR_FRAME_HOLD = "Only two adults share this frame. Two faces."

AYA_NEW_PLEASURE_FACE = (
    "At the moment the shaft seats, Aya's face shows overwhelmed joy at a new pleasure. "
    "Eyes half-closed, brows knit, cheeks flushed, mouth wide open. "
    "A continuous string of saliva keeps dripping from the tongue."
)


def _aya_new_pleasure_seat(ep: dict[str, Any], beat: dict[str, Any]) -> bool:
    """First pussy seating. Aya receiving, or Gin taking Aya's shaft. Peaks stay as written."""
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return False
    low = str(beat.get("action") or "").lower()
    if "overwhelmed joy at a new pleasure" in low:
        return False
    if "hold still joined at the base" not in low:
        return False
    if "already joined" in low or "already buried" in low or "each inward" in low:
        return False
    seat = (
        "travels into the pussy" in low
        or "travels into gin's pussy" in low
        or "travels into aya's pussy" in low
        or "travels into the hairless pussy" in low
    )
    if not seat:
        return False
    cast = {str(c) for c in (beat.get("cast") or [])}
    blob = low + " " + " ".join(sorted(cast))
    if "aya" not in blob:
        return False
    if "gin" in blob and ("gin's pussy" in low or "into gin" in low or "grown" in low):
        return True
    named_other = ("miki's pussy", "rei's pussy", "kana's pussy", "shino's pussy", "tsuno's pussy")
    if any(part in low for part in named_other):
        return False
    return "travels into the pussy" in low or "travels into the hairless pussy" in low


def _hospital_face_pair(beat: dict[str, Any]) -> bool:
    """Non-gin oral, facial, and kiss use a face frame instead of feet for the whole take.

    The horn opening kiss stays a wide two-body frame. A face crop there draws a second Aya
    in front of the woman who is already standing between the knees.
    """
    bid = str(beat.get("id") or "")
    if beat.get("facial"):
        return True
    if bid == "04-tsuno-kiss":
        return False
    if "gin" in bid:
        return False
    keys = {key for key, _strength in extra_lora_entries(beat)}
    blob = f"{beat.get('action') or ''} {beat.get('camera') or ''}"
    if "blowjob" in keys or bid == "09-kana-facial":
        return True
    return bool(_KISS_FRAME_RE.search(blob))


def _hospital_prompt_holds(ep: dict[str, Any], beat: dict[str, Any]) -> list[str]:
    """Face-safe oral and kiss cameras, side-on rides, and a two-person lock on planted sex."""
    if str(ep.get("slug") or "") != "hospital-exit-adult":
        return []
    if beat.get("facial"):
        return [FACIAL_CAMERA_LOCK]
    keys = {key for key, _strength in extra_lora_entries(beat)}
    holds: list[str] = []
    bid = str(beat.get("id") or "")
    gin = "gin" in bid
    blob = f"{beat.get('action') or ''} {beat.get('camera') or ''}"
    if "blowjob" in keys:
        holds.append(ORAL_CAMERA_HOLD if gin else ORAL_FACE_HOLD)
    # Gin's peak carries sideride and keeps its own supine pace. The rider-head-left lock is the other seats.
    if not gin and ("sideride" in keys or _nongin_rib_ride(beat)):
        holds.append(RIDE_CAMERA_HOLD)
        holds.append(RIDE_PAIR_CLAUSE)
    if not gin and bid == "01-cover" and _KISS_FRAME_RE.search(blob):
        holds.append(OPENING_KISS_HOLD)
    elif not gin and bid == "09-kana-facial":
        holds.append(FACIAL_LENS_HOLD)
    elif not gin and bid != "04-tsuno-kiss" and _KISS_FRAME_RE.search(blob) and "blowjob" not in keys:
        holds.append(FACE_PAIR_HOLD)
        if re.search(r"travels into|before the shaft enters", blob, re.I):
            holds.append(BEFORE_ACT_FULLBODY)
    elif gin and bid != "04-gin-lick" and _KISS_FRAME_RE.search(blob):
        holds.append(KISS_FRAME_HOLD)
    cast = [str(c) for c in (beat.get("cast") or [])]
    sex = bool(keys & {"blowjob", "sideride", "thrust", "mystic", "futatf"}) or bool(
        NELSON_HOLD_RE.search(str(beat.get("action") or ""))
    )
    if beat_loco(beat) == "planted" and len(cast) == 2 and sex and "sideride" not in keys and bid != "04-tsuno-kiss":
        holds.append(PAIR_FRAME_HOLD)
    return holds


def _hospital_i2v_camera(beat: dict[str, Any], cam: str) -> str:
    """Chain camera keeps the authored shot, except the hug and the Jack-O turn."""
    bid = str(beat.get("id") or "")
    if bid == "04-gin-lick":
        return (
            "The camera stays at the opening distance. "
            "Gin hugs Aya from behind, they turn face to face for the kiss, "
            "then Aya returns to the sitting pose, all inside this same picture. "
            "The place, the light, and the rendering stay the opening frame. The picture stays sharp."
        )
    if bid.endswith("-jo-set"):
        return (
            "The camera stays at the opening wide distance. "
            "Both adults stay full body, both heads and all four feet inside the frame. "
            "The body turns inside that frame. The camera sits at the head."
        )
    return cam


def _hospital_i2v_lines(beat: dict[str, Any]) -> list[str]:
    """Opening-frame motion for chain. Empty when this beat has no chain note."""
    bid = str(beat.get("id") or "")
    low = str(beat.get("action") or "").lower()
    # Name the continuation. The letters I2V in the prompt are the style that wanders the camera.
    lines = [
        "The clip starts on the opening frame and continues in one linear take. "
        "The light stays the color of that opening frame."
    ]
    if bid.endswith("-in") and "forward and back in short presses" in low:
        lines.append(
            "The shaft travels inward until the root meets the buttocks. "
            "The whole shaft is hidden inside the anus. The groin stays flush with the buttocks. "
            "After the shaft reaches the base, the hips move forward and back in short presses until the last frame. "
            "Each forward press keeps the root flush with the buttocks. The glans stays inside the anus."
        )
        if "between the open thighs" in low or "knees stay planted" in low:
            lines.append(
                "Aya's chest and cheek stay down. Both of Aya's knees stay on the ground. "
                "The shaft adult stays kneeling behind Aya. Both stay on this same ground spot."
            )
    elif bid.endswith("-in") and "hold still joined at the base" in low and "inside the anus" in low:
        lines.append(
            "The whole shaft is hidden inside the anus. The groin stays flush with the buttocks. "
            "The root stays flush with the buttocks until the last frame. The glans stays inside the anus."
        )
        if "between the calves" in low or "heels lifted" in low:
            lines.append(
                "Aya stays bent forward. Her heels stay lifted. Both feet stay on the ground. "
                "The shaft adult stays standing behind Aya."
            )
    if bid.endswith("-peak") and ("inside the anus" in low or "in the anus" in low) and "forward and back" in low:
        lines.append(
            "The root stays flush with the buttocks. The whole shaft stays hidden inside the anus. "
            "The hips move forward and back in short presses. "
            "Each forward press keeps the root flush with the buttocks. The glans stays inside the anus. "
            "White goo overflows from the join."
        )
        if "knees stay planted" in low or "between the open thighs" in low:
            lines.append(
                "Aya's chest and cheek stay down. Both of Aya's knees stay on the ground. "
                "The shaft adult stays kneeling behind Aya. Both stay on this same ground spot."
            )
        elif "heels lifted" in low or "between the calves" in low:
            lines.append(
                "Aya stays bent forward. Her heels stay lifted. Both feet stay on the ground. "
                "The shaft adult stays standing behind Aya."
            )
    if bid.endswith("-press") and ("between the open thighs" in low or "between the calves" in low):
        lines.append(
            "Aya's pose stays the pose in the opening frame. "
            "The shaft adult's torso turns a little toward the right from the left side "
            "until the body angle matches Aya. "
            "The shaft adult's feet and soles point the same way as Aya's feet and soles. "
            "The shaft adult's face looks down at Aya's back."
        )
        if "between the open thighs" in low:
            lines.append(
                "Aya's chest and cheek stay down. Both of Aya's knees stay on the ground. "
                "The glans stays pressed on the closed anus. The shaft stays outside."
            )
        elif "between the calves" in low:
            lines.append(
                "Aya stays bent forward. Her heels stay lifted. Both feet stay on the ground. "
                "The glans stays pressed on the closed anus. The shaft stays outside."
            )
    if bid.endswith("-jo-anal") and "inside the anus" in low:
        lines.append(
            "The whole shaft is hidden inside the anus. The root stays flush with the buttocks. "
            "The glans stays inside the anus. The head stays on the floor. The hips stay high."
        )
    if "moves the hips back once" in low and "hips stay back" in low:
        lines.append(
            "Once the glans clears the rim, both pelvises stay on that back mark. "
            "The hips stay back until the last frame. The shaft stays outside."
        )
    if bid == "04-toilet-afast":
        lines.append(
            "She climaxes, then the right index finger slides out of the anus. "
            "The anus stays a wide open ring. Thick brown feces clings to the fingertip. "
            "A small smear of thick brown feces clings to the skin around that open ring. "
            "The place and the rendering stay the opening frame."
        )
    if bid == "04-toilet-afpull":
        lines.append(
            "The right hand slides out of the anus. "
            "The anus stays a wide open ring. "
            "The place and the rendering stay the opening frame."
        )
    if bid == "04-toilet-afsmear":
        lines.append(
            "The right hand stays low, below the open anus. "
            "She licks that hand. The anus stays a wide open ring."
        )
    if bid == "04-toilet-out" and "licks that hand from below" in low:
        lines.append(
            "The hand stays low while she licks it. "
            "Then she straightens and walks for the rest of the clip."
        )
    if bid == "04-toilet-out" and "licks that fingertip" in low:
        lines.append(
            "The fingertip with thick brown feces goes into the open mouth. "
            "She licks that fingertip clean. Then she straightens and walks for the rest of the clip."
        )
    if bid == "04-gin-lick":
        lines.append(
            "The hug, the kiss, and Aya's return to the sitting pose stay inside this same picture. "
            "The camera distance stays the opening distance. "
            "The place, the light, and the rendering stay the opening frame. The picture stays sharp."
        )
    if bid == "04-gin-spitkiss":
        lines.append(
            "The camera moves back until Aya's left foot and Aya's right foot are inside the frame, toes visible. "
            "Both of Aya's feet stay inside the frame. "
            "The place, the light, and the rendering stay the opening frame. The picture stays sharp."
        )
    if bid.endswith("-jo-set"):
        lines.append(
            "The opening frame is the standing side view, with the receiver facing RIGHT. "
            "The body turns ninety degrees toward the LEFT in one continuous move. "
            "The legs open a little, then the head lowers onto the floor and the pose holds until the last frame. "
            "The camera sits at the head."
        )
    if bid == "10-shino" or (bid.endswith("-spot") and "shino" in bid):
        lines.append(
            "Aya and Shino face each other. Their eyes meet. "
            "Shino stays stooping. Shino's side faces the camera. The doorway stays behind Shino."
        )
    if len(lines) == 1:
        return []
    return lines


def build_beat_prompt(
    ep: dict[str, Any],
    beat: dict[str, Any],
    *,
    trigger: str = "",
    camera_pack: str | None = None,
    gpu_index: int | None = None,
) -> str:
    """Canonical H3 sections. English body, Japanese only inside 「」."""
    source = beat_source(beat)
    canvas = str(ep.get("canvas") or "16:9")
    orientation = "Horizontal 16:9" if canvas == "16:9" else "Vertical 9:16"
    world = ep.get("world") or {}
    props = ep.get("props") or {}
    keys = beat_props(ep, beat)
    style = str(ep.get("style") or "").strip().rstrip(".")
    env = str(beat.get("environment") or world.get("lock") or "").strip().rstrip(".")
    place = str(beat.get("place") or "").strip().rstrip(".")
    if str(ep.get("slug") or "") == "hospital-exit-adult" and not _is_final_footage_beat(ep, beat):
        env = _strip_exit_doorway(env)
        place = _strip_exit_doorway(place)
    env_line = env + (f". {place}" if place else "")
    if world.get("bare_set"):
        env_line += (
            ". Walls are only wet pulsating living flesh and viscera. "
            "Bare organic tissue, nothing man-made attached to the walls"
        )
    elif world.get("no_text_on_signs", True):
        env_line += ". Signs, posters, screens, and badges carry no readable letters"
    env_line += ". Adults only in frame."
    desc: list[str] = [f"[Shot 1] {orientation} {style}."]
    last_still = uses_last_still(beat)
    if last_still:
        desc.append("<Picture 1> is the opening identity lock; the clip starts exactly on it.")
        desc.append("<Picture 2> is the authored landing; the clip arrives on it at the last frame. Same faces, hair, and clothes. Arrival is at brisk walking-and-hit pace.")
        if beat_still_as(beat) == "last":
            desc.append("This shot continues the previous one without a cut until it lands on <Picture 2>.")
        elif beat_still_as(beat) == "both":
            desc.append("<Picture 1> and <Picture 2> are the same still; the clip holds this composition.")
    elif source in ("still", "chain"):
        if world.get("bare_set"):
            desc.append(
                "<Picture 1> is the identity lock; the clip starts exactly on it. "
                "Same person, same hair, fully nude bare skin. Expression and pose follow this shot's action, "
                "even if the opening frame shows a different face or a tongue out."
            )
        elif str(ep.get("slug") or "") == "hospital-exit-adult":
            desc.append(
                "<Picture 1> is the opening frame; the clip starts on it. "
                "Pose continues from it. Skin, dirt, wounds, hair, and shaft follow subject_definitions for the whole shot."
            )
        else:
            desc.append("<Picture 1> is the identity, costume, prop, and set lock; the clip starts exactly on it and the same person keeps this face, hair, and clothes until the end.")
    if source == "chain" and not last_still:
        desc.append("This shot continues the previous one without a cut.")
    bid_prompt = str(beat.get("id") or "")
    dog_spot = bid_prompt == "04-dog-spot"
    ride_pair = (
        str(ep.get("slug") or "") == "hospital-exit-adult"
        and (
            "sideride" in {key for key, _strength in extra_lora_entries(beat)}
            or bid_prompt == "04-gin-ride"
            or _nongin_rib_ride(beat)
        )
    )
    pair_ids = [str(c) for c in (beat.get("cast") or [])]
    fade_ids = {str(c) for c in (beat.get("fade_cast") or [])}
    staying = [c for c in pair_ids if c not in fade_ids]
    hospital_pair = (
        str(ep.get("slug") or "") == "hospital-exit-adult"
        and len(staying) == 2
        and "dog" not in pair_ids
    )
    if dog_spot:
        desc.append(DOG_SPOT_CONTINUITY)
    elif bid_prompt == "04-tsuno-kiss":
        # "nothing new enters" is drawn as a second woman walking into the kiss.
        desc.append(
            "One continuous take. Aya and Tsuno stay the same two adults in this one place "
            "from the first frame to the last. The standing woman is the same Aya."
        )
    elif ride_pair:
        desc.append(RIDE_CONTINUITY)
    elif hospital_pair:
        desc.append(HOSPITAL_PAIR_CONTINUITY)
    else:
        desc.append(CONTINUITY_CLAUSE)
    if str(ep.get("slug") or "") == "hospital-exit-adult" and "dog" in pair_ids:
        desc.append("The second body is the quadruped on four paws, black short hide, tan muzzle.")
    elif str(ep.get("slug") or "") == "hospital-exit-adult" and len(staying) == 2:
        desc.append("The frame holds these two adults.")
    loco = beat_loco(beat)
    if episode_tone(ep) == "mundane":
        desc.append(MUNDANE_CLAUSE)
    elif loco == "planted":
        action_txt = str(beat.get("action") or "")
        bid_now = str(beat.get("id") or "")
        if beat.get("facial"):
            desc.append(FACIAL_PACE_CLAUSE)
        else:
            # The full-nelson card is a low POV looking down. A feet-wide gameplay camera fights it.
            if "fullnelson" not in {key for key, _strength in extra_lora_entries(beat)}:
                desc.append(GAME_THIRD_PERSON_CLAUSE)
            if bid_now == "04-gin-lick" and "hugs aya" in action_txt.lower():
                desc.append(GIN_LICK_PACE_CLAUSE)
            elif "lowers her chest and cheek" in action_txt.lower():
                desc.append(LOWER_TO_FLOOR_CLAUSE)
            elif "turns to the grey wall in one continuous move" in action_txt.lower():
                desc.append(WALL_SET_CLAUSE)
            elif (
                "moves the hips back once" in action_txt.lower()
                and "hips stay back" in action_txt.lower()
            ):
                desc.append(HIPS_BACK_ONCE_CLAUSE)
            elif "turns her body ninety degrees" in action_txt.lower():
                desc.append(JO_SET_CLAUSE)
            elif (
                "moves the hips up once" in action_txt.lower()
                and "hips stay up" in action_txt.lower()
            ):
                desc.append(HIPS_UP_ONCE_CLAUSE)
            elif (
                "far long edge of the soil bed" in action_txt.lower()
                and "lowers her hip onto the soil bed" in action_txt.lower()
            ):
                desc.append(SIDE_LIE_JOIN_CLAUSE)
            elif bid_now == "04-tsuno-beckon" and "far long edge of the soil bed" in action_txt.lower():
                desc.append(SIDE_LIE_SETTLE_CLAUSE)
            elif bid_now == "04-gin-jupo":
                desc.append(GIN_ORAL_PACE_CLAUSE)
            elif bid_now == "04-gin-mouth":
                desc.append(GIN_MOUTH_PACE_CLAUSE)
            elif bid_now == "04-gin-spitkiss":
                desc.append(GIN_SPIT_PACE_CLAUSE)
            elif bid_now == "04-gin-wait":
                desc.append(
                    GIN_COLUMN_WAIT_PACE_CLAUSE if _column_rib_action(action_txt) else RIB_WAIT_PACE_CLAUSE
                )
            elif bid_now in RIB_WAIT_IDS or bid_now == "04-tsuno-wait":
                if _column_rib_action(action_txt):
                    desc.append(KISS_WAIT_PACE_CLAUSE)
                elif "both knees stay bent" in action_txt.lower() and "soles plant" in action_txt.lower():
                    desc.append(RIB_WAIT_PACE_CLAUSE)
                else:
                    desc.append(PLANTED_PACE_CLAUSE)
                    desc.append(PLANTED_CLAUSE)
            elif bid_now == "04-gin-ride":
                desc.append(
                    GIN_COLUMN_RIDE_PACE_CLAUSE if _column_rib_action(action_txt) else GIN_RIDE_PACE_CLAUSE
                )
            elif bid_now == "04-gin-peak":
                desc.append(GIN_PEAK_PACE_CLAUSE)
            elif str(bid_now).endswith("-ride") and _nongin_rib_ride(beat):
                desc.append(KISS_RIDE_PACE_CLAUSE if _column_rib_action(action_txt) else RIB_RIDE_PACE_CLAUSE)
            elif _nongin_rib_ride(beat):
                desc.append(RIB_RIDE_PACE_CLAUSE)
            elif NELSON_HOLD_RE.search(action_txt):
                desc.append(NELSON_PACE_CLAUSE)
                desc.append(NELSON_PLANTED_CLAUSE)
            elif PEE_STILL_RE.search(action_txt):
                desc.append(PEE_STILL_CLAUSE)
            elif SIT_LAP_RE.search(action_txt) and SIT_LAP_MOVE_RE.search(action_txt):
                desc.append(SIT_LAP_MOVE_CLAUSE)
            elif SIT_LAP_RE.search(action_txt):
                desc.append(SIT_LAP_CLAUSE)
            elif SLIDE_FEET_RE.search(action_txt) and SUPINE_BEFORE_RE.search(action_txt):
                desc.append(SUPINE_PACE_CLAUSE)
                desc.append(SLIDE_PACE_CLAUSE)
                desc.append(SUPINE_PLANTED_CLAUSE)
                desc.append(RIDE_PAIR_CLAUSE)
                if RIDE_FOLD_RE.search(action_txt) and not _skip_ride_fold(beat):
                    desc.append(RIDE_FOLD_CLAUSE)
            elif SLIDE_FEET_RE.search(action_txt):
                desc.append(SLIDE_PACE_CLAUSE)
                desc.append(SLIDE_PLANTED_CLAUSE)
            elif SUPINE_BEFORE_RE.search(action_txt):
                desc.append(SUPINE_PACE_CLAUSE)
                desc.append(SUPINE_PLANTED_CLAUSE)
                desc.append(RIDE_PAIR_CLAUSE)
            elif RIDE_PEAK_RE.search(action_txt):
                desc.append(RIDE_PEAK_CLAUSE)
            elif TOILET_STALL_RE.search(action_txt):
                desc.append(TOILET_STALL_CLAUSE)
            elif CARRY_LIFT_RE.search(action_txt):
                desc.append(CARRY_LIFT_PACE_CLAUSE)
            else:
                desc.append(PLANTED_PACE_CLAUSE)
                desc.append(PLANTED_CLAUSE)
    else:
        desc.append(GAME_THIRD_PERSON_CLAUSE)
        action_txt = str(beat.get("action") or "")
        if loco not in ("walk", "run") and re.search(r"feet stay in the air", action_txt, re.I):
            desc.append(EMBRACE_LIFT_PACE_CLAUSE)
        else:
            desc.append(GAMEPLAY_PACE_CLAUSE)
        if loco == "run":
            desc.append(RUN_CLAUSE)
    pack = resolve_beat_camera_pack(ep, beat, camera_pack)
    idx = gpu_index if gpu_index is not None else gpu_index_map(ep).get(str(beat.get("id") or ""), 0)
    cam = camera_line(
        ep,
        beat,
        pack_name=pack,
        gpu_index=idx,
        rotate=connect_rotates_camera(ep),
    )
    if str(ep.get("slug") or "") == "hospital-exit-adult":
        cam = _hospital_camera_text(
            cam or "",
            sideride="sideride" in {key for key, _strength in extra_lora_entries(beat)},
            face_pair=_hospital_face_pair(beat),
            authored_medium=(
                str(beat.get("id") or "")
                in (
                    "04-toilet-afin",
                    "04-toilet-afast",
                    "04-toilet-afist",
                    "04-toilet-afpull",
                    "04-toilet-afsmear",
                )
                or "fullnelson" in {key for key, _strength in extra_lora_entries(beat)}
            ),
        )
        if source == "chain":
            cam = _hospital_i2v_camera(beat, cam or "")
    if cam and str(beat.get("id") or "") == "04-dog-spot":
        cam = _strip_dog_spot_entry(cam)
    if cam:
        desc.append(cam if cam.endswith(".") else cam + ".")
    for hold_line in _hospital_prompt_holds(ep, beat):
        desc.append(hold_line)
    action_line = str(beat.get("action") or "").strip().rstrip(".")
    if str(beat.get("id") or "") == "04-dog-spot":
        action_line = _strip_dog_spot_entry(action_line).rstrip(".")
    same_take = ""
    if (
        str(ep.get("slug") or "") == "hospital-exit-adult"
        and str(beat.get("id") or "") in ("04-gin-lick", "09-kana-kiss", "09-kana-facial")
        and "one continuous take" not in action_line.lower()
    ):
        same_take = _SAME_TAKE
    desc.append(action_line + "." + same_take)
    if source == "chain" and str(ep.get("slug") or "") == "hospital-exit-adult":
        if str(beat.get("id") or "") == "04-gin-lick":
            desc[-1] = desc[-1].replace(
                "The camera moves inside this shot. ",
                "The camera distance stays the opening distance. ",
            )
        for i2v_line in _hospital_i2v_lines(beat):
            desc.append(i2v_line)
    if _aya_new_pleasure_seat(ep, beat):
        desc.append(AYA_NEW_PLEASURE_FACE)
    hold = _look_hold(ep, beat)
    if hold:
        desc.append(hold)
    if keys and surface_is_ward(ep):
        desc.append("Props in this shot stay locked: " + "; ".join(f"{k} = {str(props[k]).rstrip('.')}" for k in keys) + ".")
    if str(ep.get("violence") or "none") == "game" and beat.get("physics", False):
        desc.append(VIOLENCE_CLAUSE)
        desc.append(REALTIME_CLAUSE)
    vis = _speech_visual(ep, beat)
    if vis:
        desc.append(vis)
    if str(ep.get("slug") or "") == "hospital-exit-adult":
        desc.append("Motion stays in one linear time flow from the first frame to the last.")
        desc.append("Identity and the subject_definitions look stay locked for the whole clip.")
    else:
        desc.append("Identity, costume, and props stay locked for the whole clip.")
    sfx = str(beat.get("sfx") or "Natural ambience of the place").strip().rstrip(".")
    audio = _speech_audio(ep, beat)
    sound = sfx + "." + (f" {audio}" if audio else "")
    music = str(beat.get("music") or DEFAULT_MUSIC).strip()
    head = ""
    if last_still:
        head = STILL_LAST_HEADER + "\n\n"
    elif source in ("still", "chain"):
        head = I2VA_HEADER + "\n\n"
    body = (
        f"subject_definitions:\n{_cast_block(ep, beat)}\n\n"
        f"environment:\n{env_line}\n\n"
        f"integrated_multimodal_description:\n{' '.join(desc)}\n\n"
        f"overall_soundscape:\n{sound}\n\n"
        f"non_diegetic_music:\n{music}\n"
    )
    prefix = f"{trigger.strip()}\n" if trigger.strip() else ""
    if RIDE_FOLD_RE.search(str(beat.get("action") or "")) and not _skip_ride_fold(beat):
        prefix += RIDE_FOLD_CLAUSE + "\n"
    text = prefix + head + body
    if _nongin_rib_ride(beat) or str(beat.get("id") or "") in ("04-gin-ride", "04-gin-peak"):
        text = _strip_rib_legacy(text, peak=str(beat.get("id") or "").endswith("-peak"))
        if str(beat.get("id") or "").startswith("03-kiss"):
            text = text.replace("22cm", "24cm")
    text = apply_prompt_surface(ep, text)
    if (
        beat.get("facial")
        and str(ep.get("slug") or "") == "hospital-exit-adult"
        and not surface_is_ward(ep)
    ):
        text = text.replace("The same door stays behind Aya. ", "")
        text = text.replace("The same door stays behind Aya", "")
    return text


def validate_beat_prompt(prompt: str, *, source: str, never: list[str] | None = None, still_as: str = "first") -> list[str]:
    errs: list[str] = []
    p = prompt or ""
    if not p.strip():
        return ["prompt empty"]
    last_still = still_as in ("last", "both")
    if last_still:
        if STILL_LAST_HEADER not in p:
            errs.append("last-frame Picture 2 header missing")
        if "<Picture 1>" not in p:
            errs.append("Picture 1 tag missing")
        if "<Picture 2>" not in p:
            errs.append("Picture 2 tag missing")
    elif source in ("still", "chain"):
        if I2VA_HEADER not in p:
            errs.append("I2VA 0.00s Picture 1 header missing")
        if "<Picture 1>" not in p:
            errs.append("Picture 1 tag missing")
    else:
        if "<Picture 1>" in p or I2VA_HEADER in p or STILL_LAST_HEADER in p:
            errs.append("T2V beat must not reference Picture 1")
    for key in ("subject_definitions:", "environment:", "integrated_multimodal_description:", "overall_soundscape:", "non_diegetic_music:"):
        if key not in p:
            errs.append(f"missing {key}")
    if "[Shot 1]" not in p:
        errs.append("missing [Shot 1]")
    if cjk_outside_quotes(p):
        errs.append("Japanese outside 「」 (H3 reads it aloud)")
    for m in QUOTE_RE.finditer(p):
        inner = m.group(0)[1:-1]
        if NON_JP_SPEECH_RE.search(inner) or not KANA_RE.search(inner):
            errs.append(f"quoted speech must be Japanese kana only: 「{inner}」")
    hits = forbidden_hits(p, never=never)
    if hits:
        errs.append(f"forbidden in prompt: {hits}")
    return errs


def extra_lora_entries(beat: dict[str, Any]) -> list[tuple[str, float]]:
    """Per-beat optional LoRAs stacked after the preset (combat on fight shots)."""
    raw = beat.get("extra_loras") or []
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, float]] = []
    for item in raw:
        if isinstance(item, str):
            out.append((item, float(LORA_STRENGTHS.get(item, 1.0))))
            continue
        if isinstance(item, (list, tuple)) and item:
            key = str(item[0])
            try:
                strength = float(item[1]) if len(item) > 1 else float(LORA_STRENGTHS.get(key, 1.0))
            except (TypeError, ValueError):
                strength = float(LORA_STRENGTHS.get(key, 1.0))
            out.append((key, strength))
    return out


# Loaded LoRA keys whose prompt must contain the trained token. Missing tokens leave the file idle.
_LORA_TRIGGER_TOKENS = (
    ("cumshot", "CUMSH0T"),
    ("cmst", "cmst"),
    ("cumouf", "CUMOUF"),
    ("penis", "PENISLORA"),
    ("spoonlg", SPOON_TRIGGER),
    ("jpnmoans", "jpnMoans"),
    ("blowjob", "bl0w_j0b"),
    ("messyblow", "ME$$Y."),
    ("missionlg", "missionary_renderoverse"),
    ("cunny", "performing cunnilingus"),
    ("thumbinbutt", "thum1n8utt"),
    ("solodildo", DILDO_TRIGGER),
    ("analfinger", "anal_finger"),
    ("analfist", "4n4lfi5tin6"),
    ("fullnelson", FULLNELSON_TRIGGER),
    ("cumfacial", "cmst"),
    ("anuspussy", "Pussy"),
    ("anuspussy", "vagina"),
    ("anuspussy", "anus"),
)
# Final Thrust fires on this caption. It does not say male, and it does not say a thrust verb.
_THRUST_CAPTION = (
    "This video depicts part of sexual intercourse climax. "
    "The adult who holds the shaft keeps it inside the partner and cums inside of her. "
    "The same two adults stay in the frame."
)


def merge_trigger(base: str, beat: dict[str, Any]) -> str:
    """Preset trigger (DY) then the beat trigger (prfight2, prfin1). Empty parts drop.

    LumiReal joins only when anime2real is in extra_loras. charswap has no trigger.
    A loaded facial, penis, oral-creampie, or spoon key adds its token when the beat omitted it.
    A loaded thrust key adds the inside-finish caption when the beat omitted it.
    """
    parts = [str(base or "").strip(), str(beat.get("trigger") or "").strip()]
    keys = {key for key, _strength in extra_lora_entries(beat)}

    def joined() -> str:
        return "\n".join(p for p in parts if p)

    def tokens() -> set[str]:
        return set(re.split(r"[\s,]+", joined()))

    if "anime2real" in keys and ANIME2REAL_TRIGGER not in tokens():
        parts.append(ANIME2REAL_TRIGGER)
    for key, token in _LORA_TRIGGER_TOKENS:
        if key not in keys:
            continue
        if key == "spoonlg" and "anus" in str(beat.get("action") or "").lower():
            continue
        if " " in token:
            if token not in joined():
                parts.append(token)
        elif token not in tokens():
            parts.append(token)
    if "thrust" in keys and "cums inside" not in joined().lower():
        parts.append(_THRUST_CAPTION)
    return joined()


def _extra_lora_errors(beat: dict[str, Any], where: str) -> list[str]:
    errs: list[str] = []
    if beat.get("trigger") and CJK_RE.search(str(beat.get("trigger") or "")):
        errs.append(f"{where}: trigger must be English / LoRA tokens")
    raw = beat.get("extra_loras")
    if raw is None:
        return errs
    if is_ui_beat(beat):
        return errs
    if not isinstance(raw, list):
        return errs + [f"{where}: extra_loras must be a list of keys or [key, strength]"]
    for i, item in enumerate(raw):
        key = ""
        if isinstance(item, str):
            key = item
        elif isinstance(item, (list, tuple)) and item:
            key = str(item[0])
            if len(item) > 1:
                try:
                    s = float(item[1])
                    if s < 0 or s > 2:
                        errs.append(f"{where}: extra_loras[{i}] strength must be 0-2")
                except (TypeError, ValueError):
                    errs.append(f"{where}: extra_loras[{i}] strength must be a number")
        else:
            errs.append(f"{where}: extra_loras[{i}] must be a key or [key, strength]")
            continue
        if key and key not in LORA_FILES:
            errs.append(f"{where}: unknown extra LoRA {key}")
    return errs


def apply_extra_loras(
    preset: dict[str, Any],
    beat: dict[str, Any],
    loras_dir: Path | str | None,
    unet: str = "",
    *,
    allow_combat: bool | None = None,
    skip_note: str = "",
) -> dict[str, Any]:
    """Copy a resolved preset and append beat.extra_loras. Combat never stacks with LightX2V turbo.

    When combat actually loads, the sample plan becomes euler+beta at 12 (Larry 8-step muddies the hit).
    A beat with turbo false drops LightX2V turbo, the 8-step turbo file, and Larry, then honors beat.steps.
    TURBO-hybrid loads Combat only when High-Memory opt-in is on (A100 40GB otherwise OOM).
    charswap and anime2real load on a Ref2VA UNet only. FL2VA and TURBO-hybrid skip them.
    Combat in the same extra wins and those two keys are skipped. A loaded pair drops
    turbo4, turbo8, and Larry. anime2real also drops cinema. Both keys together use
    charswap 1.0 and anime2real 0.5; an explicit 0.5 is left as called.
    """
    extra = extra_lora_entries(beat)
    out = dict(preset)
    stack = list(preset.get("stack") or [])
    notes = list(preset.get("notes") or [])
    if beat.get("turbo") is False:
        kept: list[tuple[str, float]] = []
        dropped: list[str] = []
        for fname, strength in stack:
            low = str(fname).lower()
            if "fl2v_turbo" in low or "turbo_v4" in low:
                dropped.append(str(fname))
                continue
            kept.append((fname, float(strength)))
        stack = kept
        if dropped:
            notes.append("turbo and Larry dropped for this beat: " + ", ".join(dropped))
        out["stack"] = stack
        out["notes"] = notes
    if not extra:
        return _apply_beat_sampler(out, beat, combat_on=False)
    names = " ".join(str(s[0]).lower() for s in stack)
    turbo = "fl2v_turbo" in names
    if allow_combat is None:
        allow_combat, auto_note = combat_lora_allowed(unet=unet, combat="", high_mem=False)
        if auto_note and auto_note not in notes:
            notes.append(auto_note)
    elif skip_note and skip_note not in notes:
        notes.append(skip_note)
    combat_on = False
    combat_requested = any(key == "combat" for key, _s in extra)
    extra_keys = {key for key, _s in extra}
    both_ref2va = REF2VA_ONLY_LORA_KEYS <= extra_keys
    ref2va_unet = "ref2va" in str(unet or "").lower()
    loaded_ref2va: set[str] = set()
    for key, strength in extra:
        fname = LORA_FILES.get(key)
        if not fname:
            notes.append(f"unknown extra LoRA dropped: {key}")
            continue
        if key == "cinema":
            notes.append("cinematic LoRA skipped (heavy; not a speed/quality preset)")
            continue
        if key == "combat" and turbo:
            notes.append("combat LoRA skipped (never with LightX2V turbo)")
            continue
        if key == "combat" and not allow_combat:
            note = skip_note or "combat LoRA skipped (never with LightX2V turbo or TURBO-hybrid UNet)"
            if note not in notes:
                notes.append(note)
            continue
        if key in REF2VA_ONLY_LORA_KEYS:
            if combat_requested:
                notes.append(f"{key} LoRA skipped (combat has priority)")
                continue
            if not ref2va_unet:
                notes.append(f"{key} LoRA skipped (Ref2VA UNet only)")
                continue
            # Both keys: charswap 1.0 and anime2real 0.5. An explicit 0.5 stays 0.5.
            if both_ref2va and abs(float(strength) - 0.5) > 1e-9:
                if key == "charswap":
                    strength = 1.0
                elif key == "anime2real":
                    strength = 0.5
        path = Path(loras_dir) / fname if loras_dir is not None else None
        if path is not None and path.is_file() and not _lora_file_loadable(path):
            path.unlink()
        present = loras_dir is None or (path is not None and path.is_file())
        if not present:
            notes.append(f"optional extra LoRA missing, dropped: {fname}")
            continue
        stack.append((fname, float(strength)))
        if key == "combat":
            combat_on = True
        if key in REF2VA_ONLY_LORA_KEYS:
            loaded_ref2va.add(key)
    if loaded_ref2va:
        speed_names = {
            LORA_FILES["turbo4"].lower(),
            LORA_FILES["turbo8"].lower(),
            LORA_FILES["larry"].lower(),
        }
        kept_stack: list[tuple[str, float]] = []
        dropped_turbo: list[str] = []
        for fname, strength in stack:
            low = str(fname).lower()
            if low in speed_names or "fl2v_turbo" in low or "turbo_v4" in low or low.startswith("larry"):
                dropped_turbo.append(str(fname))
                continue
            kept_stack.append((fname, float(strength)))
        if dropped_turbo:
            notes.append("turbo4/turbo8/larry skipped for charswap/anime2real: " + ", ".join(dropped_turbo))
            stack = kept_stack
        if "anime2real" in loaded_ref2va:
            cinema_name = LORA_FILES["cinema"].lower()
            kept_cinema: list[tuple[str, float]] = []
            dropped_cinema: list[str] = []
            for fname, strength in stack:
                low = str(fname).lower()
                if low == cinema_name or "cinematic" in low or low.startswith("cinema"):
                    dropped_cinema.append(str(fname))
                    continue
                kept_cinema.append((fname, float(strength)))
            if dropped_cinema:
                notes.append("cinema skipped (anime2real): " + ", ".join(dropped_cinema))
                stack = kept_cinema
    out["stack"] = stack
    out["notes"] = notes
    if combat_requested and not combat_on:
        return out
    return _apply_beat_sampler(out, beat, combat_on=combat_on)


def _apply_beat_sampler(preset: dict[str, Any], beat: dict[str, Any], *, combat_on: bool) -> dict[str, Any]:
    """Combat defaults to 12 euler+beta. Other beats only honor an authored steps/sampler."""
    out = dict(preset)
    notes = list(out.get("notes") or [])
    if combat_on:
        steps = beat.get("steps", COMBAT_STEPS)
        sampler = beat.get("sampler") or COMBAT_SAMPLER
        scheduler = beat.get("scheduler") or COMBAT_SCHEDULER
        out["steps"] = int(steps)
        out["sampler"] = str(sampler)
        out["scheduler"] = str(scheduler)
        notes.append(f"combat sampler {sampler}+{scheduler} {int(steps)} steps")
        out["notes"] = notes
        return out
    if beat.get("steps") is not None:
        out["steps"] = int(beat["steps"])
    if beat.get("sampler"):
        out["sampler"] = str(beat["sampler"])
    if beat.get("scheduler"):
        out["scheduler"] = str(beat["scheduler"])
    return out


def _collect_extra_lora_keys(node: Any, keys: list[str]) -> None:
    """Every extra LoRA in the raw tree, including overlays that the chosen route does not expand."""
    if isinstance(node, dict):
        if "extra_loras" in node:
            for key, _strength in extra_lora_entries(node):
                if key not in keys:
                    keys.append(key)
        for value in node.values():
            _collect_extra_lora_keys(value, keys)
    elif isinstance(node, list):
        for value in node:
            _collect_extra_lora_keys(value, keys)


def cuda_available() -> bool:
    """True only when this process can see a CUDA device. Downloads do not need one."""
    if torch is None:
        return False
    try:
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def download_base_weights(models_root: Path | str) -> list[str]:
    """Stock UNet, VAE, text encoder, and the turbo LoRA. Skip a file already over 1MB."""
    notes: list[str] = []
    for url, dest in i2v_download_jobs(models_root):
        before = dest.is_file() and dest.stat().st_size > 1_000_000
        fetch_weight(url, dest)
        notes.append(f"skip existing {dest.name}" if before else f"fetched {dest.name}")
    return notes


def download_episode_weights(ep: dict[str, Any], models_root: Path | str) -> list[str]:
    """Checkpoint first, then LoRAs, then the base weights. No Comfy process and no GPU.

    A 404 on kiss or blowjob, and a 403 on a paid LoRA, must not start until the
    checkpoint file has landed. The caller stops a rendered beat after that.
    """
    models = Path(models_root)
    notes: list[str] = []
    for note in ensure_episode_checkpoint(ep, models):
        print("checkpoint:", note)
        notes.append(note)
    for note in ensure_episode_loras(ep, models / "loras"):
        print("lora:", note)
        notes.append(note)
    for note in download_base_weights(models):
        print("weight:", note)
        notes.append(note)
    return notes


def _lora_download_url(url: str) -> bool:
    """True when the URL is a weight. A Civitai model page is not a weight."""
    text = str(url or "").strip()
    if not text:
        return False
    if "civitai.com" in text.lower() and "/api/download/" not in text.lower():
        return False
    return True


def _rendered_lora_filenames(ep: dict[str, Any]) -> set[str]:
    """Filenames stacked on beats this run will draw. Unused overlays stay out."""
    names: set[str] = set()
    for beat in ep.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        for key, _strength in extra_lora_entries(beat):
            fname = LORA_FILES.get(key)
            if fname:
                names.add(fname)
    return names


def ensure_episode_loras(ep: dict[str, Any], loras_dir: Path | str) -> list[str]:
    """Fetch optional extra LoRAs into Drive models/loras. A file already over 1MB is left in place."""
    root = Path(loras_dir)
    notes: list[str] = []
    keys: list[str] = []
    for key in (ep.get("render") or {}).get("lora_prefetch") or []:
        name = str(key)
        if name not in keys:
            keys.append(name)
    _collect_extra_lora_keys(ep, keys)
    for key in keys:
        fname = LORA_FILES.get(key)
        url = LORA_URLS.get(key)
        if not fname or not url:
            continue
        if not _lora_download_url(url):
            notes.append(f"skip page {fname}")
            continue
        dest = root / fname
        if dest.is_file() and not _lora_file_loadable(dest):
            dest.unlink()
        if dest.is_file() and dest.stat().st_size > 1_000_000:
            notes.append(f"skip existing {fname}")
            continue
        print("fetch LoRA", fname)
        if fetch_text(url, dest, min_bytes=1_000_000):
            _write_lora_url(dest, url)
            notes.append(f"fetched {fname}")
        else:
            if dest.is_file():
                dest.unlink()
            notes.append(f"fetch failed {fname}")
    return notes


def resolve_unet(
    ep: dict[str, Any],
    diff_dir: Path | str,
    *,
    models_root: Path | str | None = None,
) -> str:
    """Exact checkpoint for this episode. Erotic never falls back to stock; stock never picks Eros Max."""
    key = episode_checkpoint(ep)
    spec = CHECKPOINTS.get(key)
    if not spec:
        raise EpisodeError(f"unknown checkpoint {key}")
    if spec["erotic"] and episode_lane(ep) != "erotic":
        raise EpisodeError("erotic checkpoint blocked on a stock lane")
    if spec["erotic"]:
        min_bytes = int(spec.get("min_bytes") or 1_000_000)
        if models_root:
            found = locate_erotic_checkpoint(models_root, spec)
            if found is not None:
                return found.name
        exact = Path(diff_dir) / str(spec["file"])
        if exact.is_file() and is_erotic_unet_name(exact.name) and exact.stat().st_size >= min_bytes:
            return exact.name
        raise EpisodeError(f"erotic checkpoint missing: {spec['file']} (stock fallback is forbidden)")
    return pick_stock_fl2va(diff_dir)


def ensure_episode_checkpoint(ep: dict[str, Any], models_root: Path | str) -> list[str]:
    """Use the current Eros Max file when it is already on Drive. Otherwise fetch it.

    An older alias, including beta5, does not count. H3_EROS_MAX still pins one file.
    Never download an erotic checkpoint for a stock episode. Incomplete copies stay as `*.part`.
    """
    notes: list[str] = []
    key = episode_checkpoint(ep)
    spec = CHECKPOINTS[key]
    if not spec["erotic"]:
        return notes
    if episode_lane(ep) != "erotic":
        raise EpisodeError("refusing to fetch an erotic checkpoint for a stock episode")
    dest = erotic_checkpoint_path(models_root, spec)
    min_bytes = int(spec.get("min_bytes") or 1_000_000)
    expected = int(spec.get("expected_bytes") or 0)
    want = str(spec.get("file") or "")
    found = locate_erotic_checkpoint(models_root, spec)
    explicit = (os.environ.get("H3_EROS_MAX") or "").strip()
    pinned = False
    if key == "eros-max" and explicit and found is not None:
        try:
            pinned = found.resolve() == Path(explicit).resolve()
        except OSError:
            pinned = found == Path(explicit)
    if (
        found is not None
        and _checkpoint_ready(found, min_bytes)
        and (found.name == want or pinned)
    ):
        print("reuse Drive Eros Max", found, found.stat().st_size, "no new fetch")
        notes.append(f"reused Drive copy {found}")
        return notes
    if _checkpoint_ready(dest, min_bytes):
        notes.append(f"checkpoint ready {spec['file']}")
        return notes
    url = str(spec.get("url") or "")
    if not url:
        raise EpisodeError(f"erotic checkpoint missing and no url: {spec['file']}")
    print("fetch checkpoint", spec["file"], "(resume ok, ~40GB, keep Run all if it stops)")
    if fetch_resumable(url, dest, min_bytes=min_bytes, expected_bytes=expected):
        notes.append(f"fetched {spec['file']}")
        return notes
    part = dest.with_name(dest.name + ".part")
    have = 0
    if dest.is_file():
        have = dest.stat().st_size
    elif part.is_file():
        have = part.stat().st_size
    need = expected or min_bytes
    raise EpisodeError(
        f"fetch incomplete {spec['file']}: {have} / {need} bytes kept on Drive. "
        "stock fallback is forbidden. The .part stays. "
        "Restart the runtime so this engine loads, then Run all. It continues the .part."
    )


def _stage_erotic_unet_no_symlink(
    found: Path,
    found_r: Path,
    dest: Path,
    min_bytes: int,
    err: OSError,
) -> str:
    """UNETLoader only lists diffusion_models. Drive FUSE (Errno 95) cannot symlink into it."""
    try:
        same_dir = dest.parent.resolve() == found_r.parent.resolve()
    except OSError:
        same_dir = dest.parent == found.parent
    if same_dir and is_erotic_unet_name(found_r.name):
        print("Drive cannot symlink; using", found_r.name)
        return found_r.name
    try:
        found.replace(dest)
    except OSError as move_err:
        try:
            os.link(os.fspath(found_r), os.fspath(dest))
        except OSError as link_err:
            raise EpisodeError(
                "Drive cannot place "
                f"{found.name} into {dest.parent} "
                f"(symlink: {err}; move: {move_err}; hardlink: {link_err}). "
                "Comfy UNETLoader only sees diffusion_models."
            ) from link_err
        if not _checkpoint_ready(dest, min_bytes):
            raise EpisodeError(
                f"hardlink {dest} is not a ready checkpoint after Drive refused the symlink"
            )
        print("Drive cannot symlink; hardlinked", dest.name)
        return dest.name
    if not _checkpoint_ready(dest, min_bytes):
        raise EpisodeError(f"moved {found.name} to {dest} but it is not a ready checkpoint")
    print("Drive cannot symlink; moved", found.name, "into", dest.parent)
    return dest.name


def stage_erotic_unet(ep: dict[str, Any], models_root: Path | str) -> str:
    """Point Comfy at the erotic UNet. If Drive cannot symlink, move the file into diffusion_models."""
    spec = CHECKPOINTS[episode_checkpoint(ep)]
    if not spec["erotic"]:
        return resolve_unet(ep, Path(models_root) / "diffusion_models", models_root=models_root)
    min_bytes = int(spec.get("min_bytes") or 1_000_000)
    found = locate_erotic_checkpoint(models_root, spec)
    if found is None:
        raise EpisodeError(f"erotic checkpoint missing: {spec['file']} (stock fallback is forbidden)")
    dest = Path(models_root) / "diffusion_models" / found.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        found_r = found.resolve()
    except OSError:
        found_r = found
    if dest.exists():
        try:
            same = dest.resolve() == found_r
        except OSError:
            same = dest == found
        if same and _checkpoint_ready(dest, min_bytes):
            return found.name
        if _checkpoint_ready(dest, min_bytes) and is_erotic_unet_name(dest.name):
            return dest.name
        if dest.stat().st_size < min_bytes and is_erotic_unet_name(dest.name):
            dest.unlink()
        elif dest.exists() and not is_erotic_unet_name(dest.name):
            raise EpisodeError(f"refusing to replace {dest.name} with the erotic checkpoint")
    if dest.exists() or dest.is_symlink():
        return found.name
    try:
        dest.symlink_to(found_r)
    except OSError as e:
        return _stage_erotic_unet_no_symlink(found, found_r, dest, min_bytes, e)
    return found.name


def beat_prompts(
    ep: dict[str, Any],
    *,
    trigger: str = "",
    camera_pack: str | None = None,
) -> list[tuple[dict[str, Any], str, list[str]]]:
    """Prompts for every beat that can reach the GPU (ui beats and still-less reuse beats have none)."""
    never = [str(x) for x in ((ep.get("homage") or {}).get("never") or [])]
    pack = camera_pack if camera_pack is not None else episode_camera_pack(ep)
    indexes = gpu_index_map(ep)
    out = []
    for beat in ep.get("beats") or []:
        if not beat_renders(beat):
            continue
        prompt = build_beat_prompt(
            ep,
            beat,
            trigger=merge_trigger(trigger, beat),
            camera_pack=pack,
            gpu_index=indexes.get(str(beat.get("id") or ""), 0),
        )
        errs = validate_beat_prompt(prompt, source=beat_source(beat), still_as=beat_still_as(beat), never=never)
        out.append((beat, prompt, errs))
    return out


# ---------------------------------------------------------------- roots / staging

def episodes_root(main_root: Path | str | None = None) -> Path:
    env = os.environ.get("H3_EPISODES_ROOT")
    if env:
        return Path(env)
    return Path(main_root or os.environ.get("H3_DRIVE_ROOT") or DRIVE_ROOT_DEFAULT) / EPISODES_DIRNAME


def episode_root(slug: str, main_root: Path | str | None = None) -> Path:
    if not SLUG_RE.match(slug or ""):
        raise EpisodeError(f"bad slug {slug!r}")
    return episodes_root(main_root) / slug


def ensure_episode_tree(root: Path | str) -> Path:
    root = Path(root)
    for name in EPISODE_DIRS:
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def assert_not_production_root(root: Path | str, main_root: Path | str | None = None) -> None:
    """The episode tree must never be the Grokbot root (its inbox adopts bare jpgs as Coconala jobs)."""
    r = Path(root).resolve()
    main = Path(main_root or os.environ.get("H3_DRIVE_ROOT") or DRIVE_ROOT_DEFAULT).resolve()
    if r == main or r.parent == main and r.name in ("inbox", "queued", "running", "done", "failed", "input", "output", "models"):
        raise EpisodeError(f"episode root must live under {main / EPISODES_DIRNAME}, not {r}")


def stage_still(src: Path | str, dest: Path | str, canvas: tuple[int, int]) -> Path:
    """Scale (center-crop if the aspect differs) to the exact H3 canvas. JPEG, no HUD."""
    src = Path(src)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    im = Image.open(src).convert("RGB")
    cw, ch = canvas
    target = cw / ch
    w, h = im.size
    if abs(w / h - target) > 0.01:
        if w / h > target:
            nw = int(round(h * target))
            x0 = (w - nw) // 2
            im = im.crop((x0, 0, x0 + nw, h))
        else:
            nh = int(round(w / target))
            y0 = (h - nh) // 2
            im = im.crop((0, y0, w, y0 + nh))
    im = im.resize((cw, ch), Image.LANCZOS)
    im.save(dest, "JPEG", quality=95, subsampling=0)
    return dest


def _civitai_token() -> str:
    env = str(os.environ.get("CIVITAI_API_TOKEN") or "").strip()
    if env:
        return env
    if _COLAB_USERDATA is None:
        return ""
    try:
        return str(_COLAB_USERDATA.get("CIVITAI_API_TOKEN") or "").strip()
    except Exception:
        return ""


# Drive names this key used before the current file. The update cell fetches the
# current name when one of these is already on Drive. The old file stays.
_LORA_REPLACED_FILES: dict[str, tuple[str, ...]] = {
    "anuspussy": ("anus_pussy_v2.safetensors", "anus_pussy_eros_v2.safetensors"),
    "fullnelson": ("5VR5YKXR0BFRBWJ17K3HEG5KT0.D8qyBosp.safetensors",),
    "solodildo": ("h3_base_dildo_v1.0_9250.safetensors",),
    "kiss": ("cxy_kiss_lora_h3_v01_step1750.safetensors",),
    "cumfacial": ("face_cum_000001000.safetensors",),
    "missionlg": ("MISSIONLG_H3_v1.safetensors",),
}

# These published file ids return 404. The URL stays. A Drive copy is not replaced.
_PUBLIC_404_LORA_KEYS = frozenset({"kiss", "blowjob"})


def _lora_url_record(dest: Path) -> Path:
    return dest.with_name(dest.name + ".url")


def _recorded_lora_url(dest: Path) -> str:
    rec = _lora_url_record(dest)
    if not rec.is_file():
        return ""
    try:
        return rec.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _write_lora_url(dest: Path, url: str) -> None:
    _lora_url_record(dest).write_text(str(url).strip() + "\n", encoding="utf-8")


def _lora_weight_current(dest: Path, url: str) -> bool:
    if not dest.is_file() or dest.stat().st_size <= 1_000_000:
        return False
    if not _lora_file_loadable(dest):
        return False
    return _recorded_lora_url(dest) == str(url).strip()


def refresh_downloaded_loras(loras_dir: Path | str) -> list[str]:
    """Re-fetch LoRAs already on Drive when the registered URL is not the saved one.

    ensure_episode_loras leaves a file over 1MB in place. This pass replaces that
    file. The download goes to a sibling ``.refresh`` and the previous file stays
    if the fetch fails. A registered file that is not on Drive is left absent,
    unless an older filename for that same key is already there. Page URLs are
    skipped. No GPU and no Comfy.
    """
    root = Path(loras_dir)
    root.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    for key, fname in LORA_FILES.items():
        url = str(LORA_URLS.get(key) or "").strip()
        if not fname or not url:
            continue
        if not _lora_download_url(url):
            notes.append(f"skip page {fname}")
            continue
        dest = root / fname
        retired = any((root / old).is_file() for old in _LORA_REPLACED_FILES.get(key, ()))
        if not dest.is_file() and not retired:
            notes.append(f"skip absent {fname}")
            continue
        if key in _PUBLIC_404_LORA_KEYS and (
            not dest.is_file() or (dest.stat().st_size > 1_000_000 and _lora_file_loadable(dest))
        ):
            notes.append(f"skip 404 {fname}")
            continue
        if _lora_weight_current(dest, url):
            notes.append(f"skip current {fname}")
            continue
        had = dest.is_file()
        tmp = dest.with_name(dest.name + ".refresh")
        if tmp.is_file():
            tmp.unlink()
        print("refresh LoRA", fname)
        if fetch_text(url, tmp, min_bytes=1_000_000) and _lora_weight_current_bytes(tmp):
            tmp.replace(dest)
            _write_lora_url(dest, url)
            notes.append(f"replaced {fname}" if had else f"fetched {fname}")
        else:
            if tmp.is_file():
                tmp.unlink()
            notes.append(f"refresh failed {fname}" if had else f"fetch failed {fname}")
    return notes


def _lora_weight_current_bytes(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 1_000_000 and _lora_file_loadable(path)


def _lora_file_loadable(path: Path) -> bool:
    """A real weight. A saved model page starts with HTML or JSON and must not enter Comfy."""
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    with path.open("rb") as handle:
        head = handle.read(32).lstrip().lower()
    return not (head.startswith(b"<") or head.startswith(b"{"))


def _download_head_ok(path: Path, *, allow_json: bool) -> bool:
    """Reject an HTML or JSON error page saved in place of a weight.

    episode.json is itself JSON, so the script fetch opts in with allow_json.
    """
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    with path.open("rb") as handle:
        head = handle.read(32).lstrip().lower()
    if head.startswith(b"<"):
        return False
    if head.startswith(b"{") and not allow_json:
        return False
    return True


def _civitai_host(netloc: str) -> bool:
    host = (netloc or "").lower().split(":")[0]
    return host == "civitai.com" or host.endswith(".civitai.com")


def _quote_http_url(url: str) -> str:
    """Encode non-ASCII redirect paths. Civitai 400s on raw filenames otherwise."""
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_DOWNLOAD_OPENER = urllib.request.build_opener(_NoRedirect)


def _civitai_headers(token: str = "") -> dict[str, str]:
    """Bearer for a civitai.com hop. Empty when this process has no token."""
    headers = {"User-Agent": "h3-episode"}
    tok = (token or _civitai_token()).strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def _next_civitai_location(current: str, exc: urllib.error.HTTPError) -> str:
    loc = exc.headers.get("Location") or exc.headers.get("location")
    try:
        exc.read()
    finally:
        exc.close()
    if not loc:
        raise exc
    return _quote_http_url(urllib.parse.urljoin(current, loc))


def _open_civitai(url: str, headers: dict[str, str], *, timeout: int = 120):
    """Follow Civitai redirects. Drop Authorization off civitai.com.

    R2 rejects a Bearer header on the signed URL with HTTP 400
    (Missing x-amz-content-sha256) or HTTP 403. The key stays on the first hop only.
    """
    current = _quote_http_url(url)
    hdrs = dict(headers)
    last_exc: urllib.error.HTTPError | None = None
    for _ in range(8):
        req = urllib.request.Request(current, headers=hdrs)
        try:
            return _DOWNLOAD_OPENER.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in {301, 302, 303, 307, 308}:
                raise
            current = _next_civitai_location(current, exc)
            if not _civitai_host(urllib.parse.urlsplit(current).netloc):
                hdrs.pop("Authorization", None)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("download redirect failed")


def _response_header(resp: object, name: str) -> str:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return ""
    return str(headers.get(name) or headers.get(name.lower()) or "")


def _content_length(resp: object) -> int:
    raw = _response_header(resp, "Content-Length")
    try:
        return int(raw or 0)
    except ValueError:
        return 0


def _looks_like_weight(resp: object) -> bool:
    """True when this response is the weight itself, not a page or a JSON pointer."""
    ctype = _response_header(resp, "Content-Type").lower()
    disp = _response_header(resp, "Content-Disposition").lower()
    if "html" in ctype or "json" in ctype or ctype.startswith("text/"):
        return False
    if _content_length(resp) >= 1_000_000 or "attachment" in disp or "octet-stream" in ctype:
        return True
    return "safetensors" in disp


def _json_download_url(body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except (UnicodeError, json.JSONDecodeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    for key in ("downloadUrl", "url", "signedUrl"):
        value = data.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return _quote_http_url(value)
    return ""


def _resolve_civitai_download_url(url: str, *, token: str = "", timeout: int = 60) -> str:
    """Return the URL whose body is the weight. Do not download that body here.

    A redirect off civitai.com is the signed CDN URL. wget resumes it with no
    Authorization header. A 200 on civitai.com can be the weight itself, or a
    JSON body that names the signed URL. A signed URL expires, so each resume
    pass resolves again.
    """
    current = _quote_http_url(url)
    headers = _civitai_headers(token)
    last_exc: urllib.error.HTTPError | None = None
    for _ in range(8):
        req = urllib.request.Request(current, headers=headers)
        try:
            resp = _DOWNLOAD_OPENER.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in {301, 302, 303, 307, 308}:
                raise
            nxt = _next_civitai_location(current, exc)
            if not _civitai_host(urllib.parse.urlsplit(nxt).netloc):
                return nxt
            current = nxt
            continue
        if resp is None:
            raise OSError("civitai download has no signed url")
        if _looks_like_weight(resp):
            resp.close()
            return current
        ctype = _response_header(resp, "Content-Type") or "no content-type"
        try:
            raw = resp.read(8192)
        finally:
            resp.close()
        found = _json_download_url(raw)
        if found:
            if not _civitai_host(urllib.parse.urlsplit(found).netloc):
                return found
            current = found
            continue
        raise OSError(f"civitai download has no signed url ({ctype}, {len(raw)} bytes)")
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("download redirect failed")


def fetch_text(url: str, dest: Path, *, min_bytes: int = 100, token: str = "", allow_json: bool = False) -> bool:
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        civitai = "civitai.com" in str(url).lower()
        tok = token or (_civitai_token() if civitai else "")
        if tok or civitai:
            headers = {"User-Agent": "h3-episode"}
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            if civitai:
                resp_cm = _open_civitai(url, headers, timeout=120)
            else:
                resp_cm = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)
            with resp_cm as resp, open(dest, "wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        else:
            urllib.request.urlretrieve(url, dest)
        ok = dest.is_file() and dest.stat().st_size > min_bytes and _download_head_ok(dest, allow_json=allow_json)
        if not ok and dest.is_file():
            print("fetch rejected", dest.name, dest.stat().st_size)
            dest.unlink()
        return ok
    except Exception as e:  # network
        print("fetch fail", url, e)
        if isinstance(e, urllib.error.HTTPError) and e.code == 403 and "civitai.com" in str(url).lower():
            print(
                "fetch refused",
                dest.name,
                "Civitai 403. The published file id stays. Paid access on that model refuses this account.",
            )
        if dest.is_file() and not _download_head_ok(dest, allow_json=allow_json):
            dest.unlink()
        return False


def _resume_civitai_body(url: str, part: Path) -> None:
    """Resume a weight that Civitai serves on its own host. Bearer stays on that host."""
    existing = part.stat().st_size if part.is_file() else 0
    headers = _civitai_headers()
    if existing:
        headers["Range"] = f"bytes={existing}-"
    with _open_civitai(url, headers, timeout=120) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        mode = "ab" if existing and status == 206 else "wb"
        with open(part, mode) as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)


def _resume_download_once(url: str, part: Path) -> None:
    """One pass with wget/curl Range resume. Partial file is kept on failure.

    A civitai.com URL is resolved first. The API token stays on that hop.
    wget and curl receive an off-site signed URL and no Authorization header.
    A weight served on civitai.com itself is resumed with Bearer.
    """
    part.parent.mkdir(parents=True, exist_ok=True)
    fetch_url = url
    if _civitai_host(urllib.parse.urlsplit(str(url)).netloc):
        fetch_url = _resolve_civitai_download_url(url)
    if _civitai_host(urllib.parse.urlsplit(str(fetch_url)).netloc):
        _resume_civitai_body(fetch_url, part)
        return
    wget = shutil.which("wget")
    if wget:
        r = subprocess.run(
            [wget, "-c", "--tries=3", "--timeout=60", "-O", str(part), fetch_url],
            check=False,
        )
        if r.returncode == 0:
            return
        raise OSError(f"wget exit {r.returncode}")
    curl = shutil.which("curl")
    if curl:
        r = subprocess.run(
            ["curl", "-fL", "-C", "-", "--retry", "3", "-o", str(part), fetch_url],
            check=False,
        )
        if r.returncode == 0:
            return
        raise OSError(f"curl exit {r.returncode}")
    existing = part.stat().st_size if part.is_file() else 0
    req = urllib.request.Request(
        fetch_url,
        headers={"User-Agent": "h3-episode", "Range": f"bytes={existing}-"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        mode = "ab" if existing and status == 206 else "wb"
        with open(part, mode) as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)


def fetch_resumable(
    url: str,
    dest: Path,
    *,
    min_bytes: int,
    expected_bytes: int = 0,
    tries: int = 4,
) -> bool:
    """Download a large weight to Drive, resuming `*.part` across Colab reruns."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    need = int(expected_bytes or min_bytes)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        return True
    if dest.is_file() and dest.stat().st_size > 0:
        print("incomplete file, resume as .part", dest.name, dest.stat().st_size)
        dest.replace(part)
    delay = 4
    for i in range(max(1, int(tries))):
        have = part.stat().st_size if part.is_file() else 0
        print(f"fetch {dest.name} try {i + 1}/{tries} have {have} need {need}")
        try:
            _resume_download_once(url, part)
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            print("fetch fail", dest.name, e)
        have = part.stat().st_size if part.is_file() else 0
        if have >= min_bytes and (not expected_bytes or have >= int(expected_bytes * 0.99)):
            part.replace(dest)
            print("fetched", dest.name, dest.stat().st_size)
            return True
        if i + 1 < tries:
            time.sleep(delay)
            delay = min(delay * 2, 32)
    return False


def _episode_beat_ids(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        return [str(b.get("id") or "") for b in (load_episode(path).get("beats") or [])]
    except Exception:
        return []


def bootstrap_episode(slug: str, root: Path | str, *, branch: str | None = None, repo: str = REPO) -> list[str]:
    """Pull episode.json from GitHub each run (Drive keeps the first packing otherwise). Stills never overwrite."""
    root = Path(root)
    ensure_episode_tree(root)
    br = branch or os.environ.get("H3_HELPER_BRANCH") or BRANCH
    fetched: list[str] = []
    ep_path = root / "episode.json"
    prev_ids = _episode_beat_ids(ep_path)
    staging = root / "logs" / "episode.json.fetch"
    if fetch_text(
        github_raw(f"{REPO_EPISODES_DIR}/{slug}/episode.json", repo=repo, branch=br),
        staging,
        allow_json=True,
    ):
        new_ids = _episode_beat_ids(staging)
        shutil.copy2(staging, ep_path)
        fetched.append("episode.json")
        if prev_ids and new_ids != prev_ids:
            print(f"episode.json refreshed: {len(prev_ids)} beats → {len(new_ids)} beats")
    elif not ep_path.is_file():
        raise EpisodeError(f"episode.json missing in {root} and not on GitHub ({br})")
    else:
        print(f"episode.json fetch failed, keeping Drive copy ({len(prev_ids)} beats)")
    ep = load_episode(ep_path)
    for rel in episode_assets(ep):
        dest = root / rel
        if dest.is_file():
            continue
        if fetch_text(github_raw(f"{REPO_EPISODES_DIR}/{slug}/{rel}", repo=repo, branch=br), dest, min_bytes=1000):
            fetched.append(rel)
    return fetched


# ---------------------------------------------------------------- render plan

def resolve_preset(name: str, loras_dir: Path | str | None, *, fallback: str = "fast") -> dict[str, Any]:
    """Preset → concrete LoRA files that exist. Missing optional → dropped; missing required → fallback."""
    lookup = name if name in PRESETS else canonical_preset(name)
    if lookup not in PRESETS:
        raise EpisodeError(f"unknown preset {name}")
    spec = PRESETS[lookup]
    stack: list[tuple[str, float]] = []
    notes: list[str] = []
    for key, strength, optional in spec["stack"]:
        fname = LORA_FILES[key]
        present = loras_dir is None or (Path(loras_dir) / fname).is_file()
        if present:
            stack.append((fname, float(strength)))
        elif optional:
            notes.append(f"optional LoRA missing, dropped: {fname}")
        else:
            notes.append(f"required LoRA missing: {fname} → preset {fallback}")
            fb = fallback if fallback in PRESETS else canonical_preset(fallback)
            if fb == lookup or fb not in PRESETS:
                raise EpisodeError(f"preset {name} unusable and no fallback")
            out = resolve_preset(fb, loras_dir, fallback=fb)
            out["notes"] = notes + out.get("notes", [])
            return out
    names = [s[0].lower() for s in stack]
    if any("turbo_v4" in n for n in names) and any("fl2v_turbo" in n for n in names):
        raise EpisodeError("Larry and LightX2V turbo never stack")
    if any("cinematic" in n for n in names):
        raise EpisodeError("cinematic LoRA is not a speed/quality preset")
    out: dict[str, Any] = {
        "name": name,
        "canonical": canonical_preset(name),
        "stack": stack,
        "steps": int(spec["steps"]),
        "trigger": str(spec.get("trigger") or ""),
        "notes": notes,
    }
    if spec.get("sampler"):
        out["sampler"] = str(spec["sampler"])
    if spec.get("scheduler"):
        out["scheduler"] = str(spec["scheduler"])
    return out


def apply_unet_preset_rules(preset: dict[str, Any], unet: str) -> dict[str, Any]:
    """TURBO-hybrid already has turbo baked in. LoRA patches requantize INT8 and OOM A100 40GB.

    The 4-step turbo LoRA cannot stack on this UNet. Four steps without it melts the body,
    so a speed plan rises to 8. v1.0 publishes LCM. An authored beat.steps still wins later.
    """
    if not is_turbo_hybrid_unet(unet):
        return preset
    skip_needles = ("fl2v_turbo", "turbo_v4")
    kept: list[tuple[str, float]] = []
    dropped: list[str] = []
    for fname, strength in preset.get("stack") or []:
        low = str(fname).lower()
        if any(needle in low for needle in skip_needles):
            dropped.append(str(fname))
            continue
        kept.append((fname, float(strength)))
    steps = int(preset.get("steps") or 0)
    lcm = eros_v1_uses_lcm(unet)
    sampler_now = str(preset.get("sampler") or "")
    scheduler_now = str(preset.get("scheduler") or "")
    # v1.0 publishes LCM/Simple at 8-12. Quality's beta scheduler stays off that UNet.
    needs_lcm = lcm and sampler_now != "lcm"
    needs_simple = lcm and scheduler_now != "simple"
    if not dropped and steps >= 8 and not needs_lcm and not needs_simple:
        return preset
    out = dict(preset)
    out["stack"] = kept
    notes = list(preset.get("notes") or [])
    if dropped:
        notes.append("LoRA skipped on TURBO-hybrid UNet (VRAM; turbo is baked in): " + ", ".join(dropped))
    if steps < 8:
        out["steps"] = 8
        notes.append("steps raised to 8 on TURBO-hybrid. The 4-step LoRA is not stacked, and 4 steps melts the body.")
    if needs_lcm:
        out["sampler"] = "lcm"
        notes.append("sampler set to lcm on Eros Max v1.0. Published samples are LCM.")
    if needs_simple:
        out["scheduler"] = "simple"
        notes.append("scheduler set to simple on Eros Max v1.0. Published setup is LCM/Simple, 8-12 steps.")
    out["notes"] = notes
    return out


def apply_sampler_plan(g: dict[str, Any], preset: dict[str, Any]) -> dict[str, Any]:
    """Patch KSampler after the I2VA/T2V builder. Daily Larry stays euler+simple 8 unless the preset says otherwise."""
    if "22" in g and preset.get("sampler"):
        g["22"]["inputs"]["sampler_name"] = str(preset["sampler"])
    if "23" in g:
        if preset.get("scheduler"):
            g["23"]["inputs"]["scheduler"] = str(preset["scheduler"])
        if preset.get("steps") is not None:
            g["23"]["inputs"]["steps"] = int(preset["steps"])
    return g


def chain_extra_loras(g: dict[str, Any], extra: list[tuple[str, float]]) -> dict[str, Any]:
    """Append LoraLoaderModelOnly nodes after node 2 and rewire scheduler/guider to the last one."""
    if not extra:
        return g
    if g.get("2", {}).get("class_type") != "LoraLoaderModelOnly":
        raise EpisodeError("graph has no LoRA loader to chain from (has_lora_loader False?)")
    prev = "2"
    for i, (name, strength) in enumerate(extra):
        nid = f"2{chr(ord('b') + i)}"
        g[nid] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": [prev, 0], "lora_name": name, "strength_model": float(strength)},
        }
        prev = nid
    g["23"]["inputs"]["model"] = [prev, 0]
    g["24"]["inputs"]["model"] = [prev, 0]
    return g


def build_episode_graph(
    *,
    source: str,
    first_image: str | None,
    prompt: str,
    unet: str,
    preset: dict[str, Any],
    width: int,
    height: int,
    duration_s: float,
    seed: int,
    filename_prefix: str,
    has_lora_loader: bool = True,
    has_audio_decode: bool = True,
    last_image: str | None = None,
) -> dict[str, Any]:
    stack = list(preset.get("stack") or [])
    lora_name, lora_strength = (stack[0] if stack else (None, 1.0))
    common = dict(
        prompt=prompt,
        unet=unet,
        lora_name=lora_name,
        lora_strength=float(lora_strength),
        width=int(width),
        height=int(height),
        duration_s=float(duration_s),
        seed=int(seed),
        steps=int(preset.get("steps") or 4),
        filename_prefix=filename_prefix,
        has_lora_loader=has_lora_loader,
        has_audio_decode=has_audio_decode,
    )
    if source == "t2v":
        g = build_t2v_graph(**common)
    else:
        if not first_image:
            raise EpisodeError("I2V beat needs a first image")
        g = build_i2va_graph(first_image=first_image, last_image=last_image, **common)
    if lora_name and has_lora_loader:
        chain_extra_loras(g, stack[1:])
    apply_sampler_plan(g, preset)
    errs = assert_t2v_graph(g) if source == "t2v" else assert_i2va_graph(g, expect_last=bool(last_image), homage=False)
    if errs:
        raise EpisodeError(f"graph invalid: {errs}")
    return g


def render_beat_comfy(
    *,
    source: str,
    first_image: str | None,
    prompt: str,
    comfy_dir: Path,
    canvas: tuple[int, int],
    durations: list[float],
    preset: dict[str, Any],
    seed: int,
    filename_prefix: str,
    last_image: str | None = None,
    unet: str | None = None,
    port: int = PORT,
    object_info: dict[str, Any] | None = None,
    poster: Callable[..., Any] = post_prompt,
    waiter: Callable[..., Any] = wait_prompt,
) -> dict[str, Any]:
    """Keep the canvas. On OOM, unload VRAM and retry the same length once, then shorten (10→8→6).
    A successful beat does not unload. Never drop the first frame or last-frame still."""
    obj = object_info or {}
    unet = unet or pick_stock_fl2va(comfy_dir / "models/diffusion_models")
    out_root = comfy_dir / "output"
    before = newest_mp4(out_root)
    last_err: Any = None
    for dur in durations:
        for attempt in (1, 2):
            result = _render_beat_once(
                source=source,
                first_image=first_image,
                prompt=prompt,
                unet=unet,
                preset=preset,
                canvas=canvas,
                dur=dur,
                seed=seed,
                filename_prefix=filename_prefix,
                last_image=last_image,
                obj=obj,
                out_root=out_root,
                before=before,
                port=port,
                poster=poster,
                waiter=waiter,
            )
            if result.get("ok"):
                return result["payload"]
            last_err = result.get("error")
            if result.get("oom"):
                comfy_free(port)
                if attempt == 1:
                    print("free VRAM and retry", filename_prefix, f"{dur:.0f}s")
                    continue
                break
            raise EpisodeError(str(last_err))
    raise EpisodeError(f"all durations OOM: {last_err}")


def _render_beat_once(
    *,
    source: str,
    first_image: str | None,
    prompt: str,
    unet: str,
    preset: dict[str, Any],
    canvas: tuple[int, int],
    dur: float,
    seed: int,
    filename_prefix: str,
    last_image: str | None,
    obj: dict[str, Any],
    out_root: Path,
    before: Path | None,
    port: int,
    poster: Callable[..., Any],
    waiter: Callable[..., Any],
) -> dict[str, Any]:
    g = build_episode_graph(
        source=source,
        first_image=first_image,
        prompt=prompt,
        unet=unet,
        preset=preset,
        width=canvas[0],
        height=canvas[1],
        duration_s=dur,
        seed=seed,
        filename_prefix=filename_prefix,
        has_lora_loader=("LoraLoaderModelOnly" in obj) if obj else True,
        has_audio_decode=("VAEDecodeAudio" in obj) if obj else True,
        last_image=last_image,
    )
    print("render", filename_prefix, f"{canvas[0]}x{canvas[1]}", f"{dur:.0f}s", "steps", preset.get("steps"), "loras", [s[0] for s in preset.get("stack") or []])
    res, err = poster(g, port)
    if err:
        return {"ok": False, "oom": is_oom_error(err), "error": err}
    if not (res and "prompt_id" in res):
        return {"ok": False, "oom": False, "error": str(res)}
    ok, payload = waiter(res["prompt_id"], port)
    if ok:
        videos = collect_output_videos(payload, out_root)
        fresh = newest_mp4(out_root)
        if fresh and fresh not in videos and (before is None or fresh != before):
            videos.append(fresh)
        return {
            "ok": True,
            "payload": {"videos": [str(v) for v in videos], "duration_s": dur, "canvas": f"{canvas[0]}x{canvas[1]}"},
        }
    return {"ok": False, "oom": is_oom_error(payload), "error": payload}


# ---------------------------------------------------------------- status

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def load_status(root: Path) -> dict[str, Any]:
    p = root / "status.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"beats": {}}


def save_status(root: Path, status: dict[str, Any]) -> None:
    status["updated"] = _now()
    (root / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- pipeline

def preflight(ep: dict[str, Any], root: Path | str, *, need_ffmpeg: bool = True) -> list[str]:
    """Everything that can fail before a GPU is touched."""
    errs = validate_episode(ep, root=root)
    try:
        find_font((ep.get("hud") or {}).get("font") or None)
    except HudError as e:
        errs.append(str(e))
    if need_ffmpeg and not shutil.which("ffmpeg"):
        errs.append("ffmpeg missing")
    preset_name = canonical_preset(str((ep.get("render") or {}).get("preset") or "fast"))
    trigger = PRESETS.get(preset_name, PRESETS["fast"])["trigger"]
    for beat, _prompt, perrs in beat_prompts(ep, trigger=trigger):
        for e in perrs:
            errs.append(f"{beat.get('id')}: {e}")
    return errs


def write_prompts(ep: dict[str, Any], dest_dir: Path | str, *, trigger: str = "") -> list[Path]:
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for beat, prompt, _errs in beat_prompts(ep, trigger=trigger):
        p = dest / f"{beat['id']}.txt"
        p.write_text(prompt, encoding="utf-8")
        out.append(p)
    return out


def hud_pngs(ep: dict[str, Any], beat: dict[str, Any], out_size: tuple[int, int], png_dir: Path, *, window_s: float | None = None) -> dict[str, Any]:
    """All overlays of one beat as PNGs: hud, mission (keyword coloured), completion flash, menu, timed subtitles.

    `hud.visible: false` is the cutscene grammar of the reference: dialogue shots drop bars and mission line
    and keep only subtitles. The completion flash still fires so a cutscene can close a mission.
    """
    hud_cfg = ep.get("hud") or {}
    hud = beat.get("hud") or {}
    theme_name = str(hud_cfg.get("theme") or "bandai")
    font = find_font(hud_cfg.get("font") or None)
    png_dir.mkdir(parents=True, exist_ok=True)
    bid = beat["id"]
    visible = bool(hud.get("visible", True))
    out: dict[str, Any] = {"hud": None, "mission": None, "complete": None, "menu": None, "subtitles": []}
    if visible:
        layer = render_hud_layer(out_size, hud, theme_name=theme_name, district=str(hud_cfg.get("district_label") or ""), icons=list(hud_cfg.get("icons") or []), font_path=font)
        out["hud"] = png_dir / f"{bid}-hud.png"
        layer.save(out["hud"])
        mission = render_mission_layer(out_size, str(hud.get("mission") or ""), theme_name=theme_name, font_path=font, keyword=str(hud.get("mission_keyword") or ""))
        out["mission"] = png_dir / f"{bid}-mission.png"
        mission.save(out["mission"])
    if hud.get("complete"):
        cmp_layer = render_complete_layer(out_size, str(hud_cfg.get("complete_text") or "ミッション完了"), theme_name=theme_name, font_path=font)
        out["complete"] = png_dir / f"{bid}-complete.png"
        cmp_layer.save(out["complete"])
    if is_ui_beat(beat):
        menu = beat.get("menu") or {}
        layer = render_menu_layer(out_size, title=str(menu.get("title") or ""), items=[str(x) for x in menu.get("items") or []], selected=int(menu.get("selected", 0) or 0), theme_name=theme_name, font_path=font)
        out["menu"] = png_dir / f"{bid}-menu.png"
        layer.save(out["menu"])
    speech = beat.get("speech") or []
    if speech and hud_cfg.get("subtitles", True):
        seconds = float(window_s if window_s is not None else beat_window(ep, beat)[1])
        for i, (item, (a, b)) in enumerate(zip(speech, subtitle_windows(speech, seconds))):
            text = str(item.get("text") or item.get("line") or "")
            layer = render_subtitle_layer(out_size, text, theme_name=theme_name, font_path=font, above_mission=visible)
            p = png_dir / f"{bid}-sub{i}.png"
            layer.save(p)
            out["subtitles"].append((p, a, b))
    return out


def reuse_source(ep: dict[str, Any], beat: dict[str, Any], root: Path) -> Path | None:
    """raw/<beat>.mp4 of a sibling episode named by `reuse: "slug/beat-id"` (same Drive episodes/ folder)."""
    reuse = str(beat.get("reuse") or "")
    m = REUSE_RE.match(reuse)
    if not m:
        return None
    return Path(root).parent / m.group(1) / "raw" / f"{m.group(2)}.mp4"


def materialize_reuse(
    ep: dict[str, Any],
    root: Path | str,
    *,
    fresh: bool = False,
    force_ids: set[str] | None = None,
) -> dict[str, str]:
    """Copy reusable takes into raw/ so the rest of the pipeline sees plain raw clips. Returns beat id → source."""
    root = Path(root)
    force = force_ids or set()
    copied: dict[str, str] = {}
    for beat in ep.get("beats") or []:
        src = reuse_source(ep, beat, root)
        if src is None:
            continue
        dest = root / "raw" / f"{beat['id']}.mp4"
        if dest.is_file() and not fresh and str(beat.get("id") or "") not in force:
            continue
        if not src.is_file():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied[beat["id"]] = str(src)
    return copied


def previous_footage(ep: dict[str, Any], idx: int, root: Path, raw: Path, *, apply_trim: bool = True) -> tuple[Path, float]:
    """(raw clip, time inside it) of the nearest earlier non-ui beat's window end. Chain frames and menu freezes start here."""
    beats = ep.get("beats") or []
    for j in range(idx - 1, -1, -1):
        prev = beats[j]
        if is_ui_beat(prev):
            continue
        clip = raw / f"{prev['id']}.mp4"
        if not clip.is_file():
            raise EpisodeError(f"{beats[idx]['id']}: needs the previous clip first: {clip}")
        start, seconds = beat_window(ep, prev) if apply_trim else (0.0, probe_duration(clip))
        return clip, start + seconds - 0.12
    raise EpisodeError(f"{beats[idx]['id']}: no footage before this beat")


def materialize_ui_beat(ep: dict[str, Any], idx: int, root: Path, raw: Path, *, apply_trim: bool = True) -> Path:
    """A ui beat's raw clip: the previous beat frozen at its cut point, held for `seconds`. No GPU."""
    beat = (ep.get("beats") or [])[idx]
    clip, at = previous_footage(ep, idx, root, raw, apply_trim=apply_trim)
    frame = extract_frame(clip, root / "input" / f"{beat['id']}-freeze.jpg", at_s=at)
    size = probe_video_size(clip)
    if size == (0, 0):
        size = canvas_for(ep)
    return still_clip(frame, raw / f"{beat['id']}.mp4", seconds=float(beat.get("seconds") or UI_SECONDS[0]), canvas=size)


def _card_images(ep: dict[str, Any], root: Path, out_size: tuple[int, int], png_dir: Path) -> tuple[Path | None, Path | None]:
    cards = ep.get("cards") or {}
    hud_cfg = ep.get("hud") or {}
    font = find_font(hud_cfg.get("font") or None)
    title_png: Path | None = None
    end_png: Path | None = None
    beats = ep.get("beats") or []
    if cards.get("title", True):
        img = cards.get("title_image")
        if not img:
            for c in (ep.get("cast") or {}).values():
                if isinstance(c, dict) and c.get("ref_still"):
                    img = c["ref_still"]
                    break
        if not img and beats and beats[0].get("still"):
            img = beats[0]["still"]
        title_png = png_dir / "card-title.png"
        render_title_card(out_size, title=str(ep.get("title") or ""), subtitle=str(ep.get("subtitle") or ""), kicker=str(cards.get("kicker") or ORIGINAL_LINE), image=(root / img) if img else None, font_path=font).save(title_png)
    if cards.get("end", True):
        img = cards.get("end_image")
        if not img and beats and beats[-1].get("still"):
            img = beats[-1]["still"]
        lines = [str(x) for x in (cards.get("end_lines") or [])] or [str(cards.get("disclaimer") or ""), ORIGINAL_LINE]
        end_png = png_dir / "card-end.png"
        render_end_card(out_size, title=str(cards.get("end_title") or ep.get("title") or ""), lines=lines, image=(root / img) if img else None, font_path=font).save(end_png)
    return title_png, end_png


def _fail_card_image(ep: dict[str, Any], root: Path, raw: Path, out_size: tuple[int, int], png_dir: Path, *, apply_trim: bool) -> Path | None:
    """The ミッション失敗 freeze: last beat's cut point (default), an authored image, or plain dark."""
    cards = ep.get("cards") or {}
    fail = cards.get("fail")
    if not fail:
        return None
    hud_cfg = ep.get("hud") or {}
    font = find_font(hud_cfg.get("font") or None)
    beats = ep.get("beats") or []
    img: Path | None = None
    rel = fail_image_rel(ep)
    if rel:
        img = root / rel
    elif str(fail.get("image") or "last-frame") == "last-frame" and beats:
        clip, at = previous_footage(ep, len(beats), root, raw, apply_trim=apply_trim)
        img = extract_frame(clip, root / "input" / "fail-freeze.jpg", at_s=at)
    png = png_dir / "card-fail.png"
    render_fail_card(out_size, text=str(fail.get("text") or FAIL_TEXT_DEFAULT), reason=str(fail.get("reason") or ""), image=img, theme_name=str(hud_cfg.get("theme") or "bandai"), font_path=font).save(png)
    return png


def finish_episode(ep: dict[str, Any], root: Path | str, *, raw_dir: Path | str | None = None, out_name: str | None = None, apply_trim: bool = True) -> Path:
    """raw/<beat>.mp4 → hud/<beat>.mp4 → cards → final/<slug>-<stamp>.mp4 (+ latest.mp4).

    Reuse beats are copied in when missing, ui beats are frozen from the previous clip, trims are applied
    (`apply_trim=False` for stills previews whose held stills are shorter than any trim window).
    """
    root = Path(root)
    ensure_episode_tree(root)
    raw = Path(raw_dir) if raw_dir else root / "raw"
    if raw == root / "raw":
        materialize_reuse(ep, root)
    out_size = output_size_for(ep)
    png_dir = root / "hud" / "png"
    cs = card_seconds(ep)
    ordered: list[Path] = []
    for idx, beat in enumerate(ep.get("beats") or []):
        if is_ui_beat(beat):
            src = materialize_ui_beat(ep, idx, root, raw, apply_trim=apply_trim)
            start, seconds = 0.0, float(beat.get("seconds") or UI_SECONDS[0])
        else:
            src = raw / f"{beat['id']}.mp4"
            if not src.is_file():
                raise EpisodeError(f"raw clip missing: {src}")
            start, seconds = beat_window(ep, beat) if apply_trim else (0.0, probe_duration(src))
        pngs = hud_pngs(ep, beat, out_size, png_dir, window_s=seconds)
        dest = root / "hud" / f"{beat['id']}.mp4"
        compose_beat(
            src,
            dest,
            out_size=out_size,
            hud_png=pngs["hud"],
            mission_png=pngs["mission"],
            complete_png=pngs["complete"],
            trim_start=start if apply_trim else 0.0,
            trim_seconds=seconds if apply_trim else None,
            subtitles=pngs["subtitles"],
            menu_png=pngs["menu"],
        )
        ordered.append(dest)
    title_png, end_png = _card_images(ep, root, out_size, png_dir)
    fail_png = _fail_card_image(ep, root, raw, out_size, png_dir, apply_trim=apply_trim)
    clips: list[Path] = []
    if title_png:
        clips.append(card_clip(title_png, root / "hud" / "00-title.mp4", seconds=cs["title"], out_size=out_size))
    clips.extend(ordered)
    if fail_png:
        clips.append(card_clip(fail_png, root / "hud" / "98-fail.mp4", seconds=cs["fail"], out_size=out_size, fade_in_s=0.0))
    if end_png:
        clips.append(card_clip(end_png, root / "hud" / "99-end.mp4", seconds=cs["end"], out_size=out_size))
    cfg = ep.get("stitch") or {}
    name = out_name or f"{ep['slug']}-{_now()}.mp4"
    final = root / "final" / name
    stitch(clips, final, out_size=out_size, transition=str(cfg.get("transition") or "xfade"), xfade_s=float(cfg.get("xfade_s", 0.35)), loudnorm=bool(cfg.get("loudnorm", True)))
    latest = root / "final" / "latest.mp4"
    shutil.copy2(final, latest)
    (root / "final" / "latest.txt").write_text(final.name + "\n", encoding="utf-8")
    return final


def _stage_frame(src: Path, dest: Path, canvas: tuple[int, int], comfy_input: Path | None) -> str:
    stage_still(src, dest, canvas)
    if comfy_input is None:
        return dest.name
    return stage_image_into_input(dest, comfy_input)


_START_FROM_BEGINNING = frozenset({"", "最初から", "はじめから", "最初", "start", "first", "beginning"})
_BEAT_SIG_KEYS = (
    "id",
    "source",
    "connect",
    "still_as",
    "action",
    "camera",
    "extra_loras",
    "trigger",
    "cast",
    "trim",
    "steps",
    "turbo",
    "voices",
    "sfx",
)


def normalize_start_label(start_at: str | None) -> str:
    """Empty means render from the first beat. A beat id redraws that beat and everything after it."""
    label = str(start_at or "").strip()
    if label.casefold() in _START_FROM_BEGINNING or label in _START_FROM_BEGINNING:
        return ""
    return label


def beat_content_sig(beat: dict[str, Any]) -> str:
    """Identity of the prepared beat. A mismatch means the clip on disk was filmed for different settings."""
    payload = {key: beat.get(key) for key in _BEAT_SIG_KEYS if key in beat}
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def beat_needs_previous(beat: dict[str, Any]) -> bool:
    """Chain and last-frame landings take Picture 1 from the previous footage beat."""
    if is_ui_beat(beat):
        return True
    source = beat_source(beat)
    if source == "chain":
        return True
    return source == "still" and beat_still_as(beat) == "last"


def _previous_footage_index(beats: list[dict[str, Any]], idx: int) -> int | None:
    for j in range(idx - 1, -1, -1):
        if not is_ui_beat(beats[j]):
            return j
    return None


def render_start_index(
    beats: list[dict[str, Any]],
    start_at: str | None,
    raw_dir: Path | str,
    status: dict[str, Any] | None = None,
) -> int:
    """Index of the first beat to draw for this run.

    The beat list is already the story from the current Colab settings. An id that is not in
    that list stops the run. A chain start walks backward when the previous clip is missing or
    was filmed for a different prepared beat, so the continuation still follows this route.
    """
    label = normalize_start_label(start_at)
    if not label:
        return 0
    ids = [str(b.get("id") or "") for b in beats]
    matches = [i for i, bid in enumerate(ids) if bid == label]
    if not matches:
        route = " → ".join(ids)
        raise EpisodeError(
            f"開始シーン {label} は今の Colab 設定の並びには無い。空欄なら最初から。今の話: {route}"
        )
    if len(matches) > 1:
        raise EpisodeError(f"開始シーン {label} がこの並びで {len(matches)} 回ある")
    idx = matches[0]
    raw = Path(raw_dir)
    saved_beats = (status or {}).get("beats") or {}
    seen: set[int] = set()
    while idx > 0 and beat_needs_previous(beats[idx]) and idx not in seen:
        seen.add(idx)
        prev = _previous_footage_index(beats, idx)
        if prev is None:
            break
        prev_beat = beats[prev]
        prev_id = str(prev_beat.get("id") or "")
        clip = raw / f"{prev_id}.mp4"
        saved = str((saved_beats.get(prev_id) or {}).get("sig") or "")
        current = beat_content_sig(prev_beat)
        if not clip.is_file():
            print("start earlier, previous clip missing:", prev_id)
            idx = prev
            continue
        if saved and saved != current:
            print("start earlier, previous clip is from different settings:", prev_id)
            idx = prev
            continue
        break
    return idx


def _first_frame_for(beat: dict[str, Any], idx: int, ep: dict[str, Any], root: Path, canvas: tuple[int, int], comfy_input: Path | None) -> str | None:
    source = beat_source(beat)
    if source == "t2v":
        return None
    staged = root / "input" / f"{beat['id']}.jpg"
    if beat_still_as(beat) == "last":
        prev_clip, at = previous_footage(ep, idx, root, root / "raw")
        tmp = root / "input" / f"{beat['id']}-from.jpg"
        extract_frame(prev_clip, tmp, at_s=at)
        return _stage_frame(tmp, staged, canvas, comfy_input)
    if source == "still" or beat_still_as(beat) == "both":
        if not beat.get("still"):
            raise EpisodeError(f"{beat['id']}: reuse source not on disk and no still to render from")
        return _stage_frame(root / str(beat["still"]), staged, canvas, comfy_input)
    prev_clip, at = previous_footage(ep, idx, root, root / "raw")
    tmp = root / "input" / f"{beat['id']}-last.jpg"
    extract_frame(prev_clip, tmp, at_s=at)
    return _stage_frame(tmp, staged, canvas, comfy_input)


def _last_frame_for(beat: dict[str, Any], root: Path, canvas: tuple[int, int], comfy_input: Path | None) -> str | None:
    if not uses_last_still(beat):
        return None
    staged = root / "input" / f"{beat['id']}-end.jpg"
    return _stage_frame(root / str(beat["still"]), staged, canvas, comfy_input)


def run_episode(
    ep: dict[str, Any],
    root: Path | str,
    *,
    models_root: Path | str | None = None,
    comfy_dir: Path | str | None = None,
    dry_run: bool = False,
    fresh: bool = False,
    preset_override: str | None = None,
    camera_pack_override: str | None = None,
    connect_override: str | None = None,
    end_connect_override: str | None = None,
    combat_override: str | None = None,
    story_override: str | None = None,
    invite_pose_override: str | None = None,
    ride_bent_override: str | None = None,
    ride_column_override: str | None = None,
    toilet_override: str | None = None,
    gin_override: str | None = None,
    tsuno_override: str | None = None,
    dog_override: str | None = None,
    species_override: str | None = None,
    appear_override: str | dict[str, Any] | None = None,
    scenes_override: str | dict[str, Any] | None = None,
    rei_mast_override: str | None = None,
    rei_toilet_override: str | None = None,
    rei_beast_override: str | None = None,
    rei_moth_override: str | None = None,
    rei_attack_override: str | None = None,
    rei_kiss_override: str | None = None,
    rei_oral_override: str | None = None,
    rei_pose_override: str | None = None,
    appearance_override: str | dict[str, Any] | None = None,
    checkpoint_override: str | None = None,
    missionlg_override: str | None = None,
    messyblow_override: str | None = None,
    closeup_override: str | None = None,
    place_override: str | None = None,
    time_override: str | None = None,
    weather_override: str | None = None,
    dirt_override: str | None = None,
    camera_distance_override: str | None = None,
    seed_override: str | int | None = None,
    aya_look_override: str | None = None,
    enemy_kind_override: str | None = None,
    enemy_look_override: str | None = None,
    enemy_looks_override: dict[str, str] | str | None = None,
    start_at: str | None = None,
    port: int = PORT,
    object_info: dict[str, Any] | None = None,
    poster: Callable[..., Any] = post_prompt,
    waiter: Callable[..., Any] = wait_prompt,
) -> Path:
    """The one click: preflight → every beat → HUD → cards → stitch. Resumes from raw/."""
    root = Path(root)
    ensure_episode_tree(root)
    ep = prepare_episode(
        ep,
        connect_override=connect_override,
        end_connect_override=end_connect_override,
        camera_pack_override=camera_pack_override,
        preset_override=preset_override,
        combat_override=combat_override,
        story_override=story_override,
        invite_pose_override=invite_pose_override,
        ride_bent_override=ride_bent_override,
        ride_column_override=ride_column_override,
        toilet_override=toilet_override,
        gin_override=gin_override,
        tsuno_override=tsuno_override,
        dog_override=dog_override,
        species_override=species_override,
        appear_override=appear_override,
        scenes_override=scenes_override,
        rei_mast_override=rei_mast_override,
        rei_toilet_override=rei_toilet_override,
        rei_beast_override=rei_beast_override,
        rei_moth_override=rei_moth_override,
        rei_attack_override=rei_attack_override,
        rei_kiss_override=rei_kiss_override,
        rei_oral_override=rei_oral_override,
        rei_pose_override=rei_pose_override,
        appearance_override=appearance_override,
        checkpoint_override=checkpoint_override,
        missionlg_override=missionlg_override,
        messyblow_override=messyblow_override,
        closeup_override=closeup_override,
        place_override=place_override,
        time_override=time_override,
        weather_override=weather_override,
        dirt_override=dirt_override,
        camera_distance_override=camera_distance_override,
        seed_override=seed_override,
        aya_look_override=aya_look_override,
        enemy_kind_override=enemy_kind_override,
        enemy_look_override=enemy_look_override,
        enemy_looks_override=enemy_looks_override,
    )
    print(
        describe_run(
            connect=episode_connect(ep),
            end_connect=episode_end_connect(ep),
            camera=episode_camera_pack(ep),
            preset=str((ep.get("render") or {}).get("preset") or ""),
            combat=episode_combat(ep),
            missionlg=str((ep.get("render") or {}).get("missionlg") or ""),
            messyblow=str((ep.get("render") or {}).get("messyblow") or ""),
            closeup=str((ep.get("render") or {}).get("closeup") or ""),
            story=episode_story(ep),
            invite_pose=episode_invite_pose(ep),
            ride_bent=str((ep.get("render") or {}).get("ride_bent") or ""),
            ride_column=str((ep.get("render") or {}).get("ride_column") or ""),
            toilet=episode_toilet(ep),
            gin=episode_gin(ep),
            tsuno=episode_tsuno(ep),
            dog=episode_dog(ep),
            species=episode_species(ep),
            appear=episode_appear(ep),
            scenes=(ep.get("render") or {}).get("scenes"),
            episode=str(ep.get("slug") or ""),
            rei_mast=str((ep.get("render") or {}).get("rei_mast") or ""),
            rei_toilet=str((ep.get("render") or {}).get("rei_toilet") or ""),
            rei_beast=str((ep.get("render") or {}).get("rei_beast") or ""),
            rei_moth=str((ep.get("render") or {}).get("rei_moth") or ""),
            rei_attack=str((ep.get("render") or {}).get("rei_attack") or ""),
            rei_kiss=str((ep.get("render") or {}).get("rei_kiss") or ""),
            rei_oral=str((ep.get("render") or {}).get("rei_oral") or ""),
            rei_pose=str((ep.get("render") or {}).get("rei_pose") or ""),
            surface=ep.get("render") if isinstance(ep.get("render"), dict) else {},
        )
    )
    errs = preflight(ep, root)
    if errs:
        raise EpisodeError("preflight failed:\n- " + "\n- ".join(errs))
    canvas = canvas_for(ep)
    render_cfg = ep.get("render") or {}
    preset_name = str(preset_override or render_cfg.get("preset") or "fast")
    fallback = str(render_cfg.get("fallback_preset") or "fast")
    pack_name = episode_camera_pack(ep, camera_pack_override)
    if pack_name and pack_name not in CAMERA_PACKS:
        raise EpisodeError(f"unknown camera_pack {pack_name}")
    seed = int(render_cfg.get("seed") or 42)
    status = load_status(root)
    status.update({
        "slug": ep.get("slug"),
        "canvas": f"{canvas[0]}x{canvas[1]}",
        "preset_requested": preset_name,
        "camera_pack": pack_name,
        "connect": episode_connect(ep),
        "lane": episode_lane(ep),
        "checkpoint": episode_checkpoint(ep),
        "dry_run": bool(dry_run),
    })
    comfy = Path(comfy_dir or os.environ.get("H3_COMFY_DIR") or COMFY_DIR_DEFAULT)
    comfy_input: Path | None = None
    loras_dir: Path | None = None
    preset: dict[str, Any]
    unet_name = str(CHECKPOINTS.get(episode_checkpoint(ep), {}).get("file") or "")
    if dry_run:
        preset = resolve_preset(preset_name, None, fallback=fallback)
        if episode_checkpoint(ep) == "eros-max":
            preset = apply_unet_preset_rules(preset, unet_name)
    else:
        models = Path(models_root or os.environ.get("H3_MODELS_ROOT") or (Path(os.environ.get("H3_DRIVE_ROOT") or DRIVE_ROOT_DEFAULT) / "models"))
        loras_dir = models / "loras"
        weight_notes = download_episode_weights(ep, models)
        needed = _rendered_lora_filenames(ep)
        failed = [
            note
            for note in weight_notes
            if note.startswith("fetch failed ") and note[len("fetch failed ") :] in needed
        ]
        unused = [
            note
            for note in weight_notes
            if note.startswith("fetch failed ") and note not in failed
        ]
        if unused:
            print("この並びでは使わないので止めていません:", ", ".join(unused))
        if failed:
            dead = {LORA_FILES["kiss"], LORA_FILES["blowjob"]}
            public_404 = any(note[len("fetch failed ") :] in dead for note in failed)
            tail = "チェックポイントは着地済み。このファイルが Drive に無い拍は描かない。"
            if public_404:
                tail = "公開 URL は 404。" + tail
            raise EpisodeError("LoRA の取得が止まりました: " + ", ".join(failed) + "。" + tail)
        weights_only = os.environ.get("H3_WEIGHTS_ONLY") == "1" or not cuda_available()
        if weights_only:
            raise WeightsReady(
                "取得だけ終わりました。チェックポイントと LoRA は Drive にあります。"
                "動画はランタイムを A100 にして、もう一度 Run all。"
            )
        ensure_comfy(comfy, root, models, need_r2v=False)
        vram = comfy_vram_for_lane(episode_lane(ep))
        # object_info caches the UNet list. Place Eros Max, then start (or restart).
        comfy_was_up = comfy_up(port)
        unet = stage_erotic_unet(ep, models)
        if comfy_was_up:
            stop_comfy(port)
        start_comfy(comfy, port=port, vram=vram)
        print("comfy vram", vram)
        unet_name = unet
        print("unet", unet, "lane", episode_lane(ep), "checkpoint", episode_checkpoint(ep))
        preset = apply_unet_preset_rules(resolve_preset(preset_name, loras_dir, fallback=fallback), unet)
        comfy_input = comfy / "input"
        if object_info is None:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/object_info", timeout=60) as r:
                object_info = json.loads(r.read().decode())
            if "MiniMaxH3ImageToVideo" not in (object_info or {}):
                raise EpisodeError("MiniMaxH3ImageToVideo missing in ComfyUI")
    vram_gb = detect_vram_gb(dry_run=dry_run)
    ram_gb = 0.0 if dry_run else detect_ram_gb()
    high_mem = is_high_mem(vram_gb=vram_gb, ram_gb=ram_gb)
    allow_combat, combat_note = combat_lora_allowed(
        unet=unet_name,
        combat=episode_combat(ep),
        high_mem=high_mem,
    )
    status["combat"] = episode_combat(ep) or "auto"
    status["high_mem"] = high_mem
    if combat_note:
        print("combat:", combat_note)
    for note in preset.get("notes") or []:
        print("preset:", note)
    status["preset"] = preset["name"]
    status["preset_canonical"] = preset.get("canonical") or canonical_preset(preset_name)
    if not dry_run:
        status["unet"] = unet
    save_status(root, status)
    never = [str(x) for x in ((ep.get("homage") or {}).get("never") or [])]
    beats = ep.get("beats") or []
    gpu_indexes = gpu_index_map(ep)
    start_label = normalize_start_label(start_at)
    redraw_from = render_start_index(beats, start_label, root / "raw", status)
    redo_all = fresh and not start_label
    if start_label:
        route_ids = [str(b.get("id") or "") for b in beats]
        print(
            "start:",
            beats[redraw_from]["id"],
            f"({redraw_from + 1}/{len(beats)})",
            "→",
            " → ".join(route_ids[redraw_from:]),
        )
    force_ids = {
        str(b.get("id") or "")
        for i, b in enumerate(beats)
        if redo_all or (bool(start_label) and i >= redraw_from)
    }
    reused = materialize_reuse(ep, root, fresh=redo_all, force_ids=force_ids)
    by_id = {str(b.get("id") or ""): b for b in beats}
    for bid, src in reused.items():
        print("reuse", bid, "←", src)
        row: dict[str, Any] = {"state": "done", "source": "reuse", "reused": src, "finished": _now()}
        if bid in by_id:
            row["sig"] = beat_content_sig(by_id[bid])
        status["beats"][bid] = row
    for idx, beat in enumerate(beats):
        bid = beat["id"]
        raw_out = root / "raw" / f"{bid}.mp4"
        redo = redo_all or (bool(start_label) and idx >= redraw_from)
        if is_ui_beat(beat):
            status["beats"][bid] = {"state": "done", "source": "ui"}
            continue
        if bid in reused and raw_out.is_file():
            continue
        if raw_out.is_file() and not redo:
            print("skip (exists)", raw_out.name)
            status["beats"].setdefault(bid, {})["state"] = "done"
            continue
        source = beat_source(beat)
        if beat.get("reuse"):
            print("reuse source missing, rendering instead:", bid, reuse_source(ep, beat, root))
        prompt = build_beat_prompt(
            ep,
            beat,
            trigger=merge_trigger(preset.get("trigger") or "", beat),
            camera_pack=pack_name,
            gpu_index=gpu_indexes.get(bid, 0),
        )
        perrs = validate_beat_prompt(prompt, source=source, still_as=beat_still_as(beat), never=never)
        if perrs:
            raise EpisodeError(f"{bid}: {perrs}")
        (root / "logs" / f"{bid}.prompt.txt").write_text(prompt, encoding="utf-8")
        status["beats"][bid] = {"state": "running", "source": source, "started": _now()}
        save_status(root, status)
        beat_preset = apply_extra_loras(
            preset,
            beat,
            loras_dir,
            unet=unet_name,
            allow_combat=allow_combat,
            skip_note=combat_note,
        )
        for note in beat_preset.get("notes") or []:
            if note not in (preset.get("notes") or []):
                print("preset:", note)
        try:
            if dry_run:
                first = _first_frame_for(beat, idx, ep, root, canvas, None)
                last = _last_frame_for(beat, root, canvas, None)
                hue = (idx * 37) % 255
                gpu_s = beat_clip_seconds(ep, beat)
                synthetic_clip(raw_out.with_suffix(".part.mp4"), seconds=gpu_s, canvas=canvas, color=f"0x{hue:02x}{(120 + idx * 13) % 255:02x}{(200 - idx * 11) % 255:02x}", tone_hz=220 + idx * 40)
                result = {"videos": [str(raw_out.with_suffix(".part.mp4"))], "duration_s": gpu_s, "first": first, "last": last}
            else:
                first = _first_frame_for(beat, idx, ep, root, canvas, comfy_input)
                last = _last_frame_for(beat, root, canvas, comfy_input)
                result = render_beat_comfy(
                    source=source,
                    first_image=first,
                    last_image=last,
                    prompt=prompt,
                    comfy_dir=comfy,
                    canvas=canvas,
                    durations=duration_ladder(ep, beat),
                    preset=beat_preset,
                    seed=seed + idx,
                    filename_prefix=f"video/h3_ep_{ep['slug']}_{bid}",
                    unet=unet_name,
                    port=port,
                    object_info=object_info,
                    poster=poster,
                    waiter=waiter,
                )
            videos = [Path(v) for v in result.get("videos") or [] if Path(v).is_file()]
            if not videos:
                raise EpisodeError(f"{bid}: no mp4 produced")
            src = videos[-1]
            if src.resolve() != raw_out.resolve():
                shutil.copy2(src, raw_out)
                if src.name.endswith(".part.mp4"):
                    src.unlink(missing_ok=True)
            status["beats"][bid].update({
                "state": "done",
                "raw": str(raw_out),
                "duration_s": result.get("duration_s"),
                "finished": _now(),
                "sig": beat_content_sig(beat),
            })
        except Exception as e:
            status["beats"][bid].update({"state": "failed", "error": str(e)[:2000]})
            save_status(root, status)
            raise
        save_status(root, status)
    final = finish_episode(ep, root)
    status["final"] = str(final)
    save_status(root, status)
    print("FINAL", final)
    return final


def stills_trailer(ep: dict[str, Any], root: Path | str, *, seconds_per_beat: float = 2.5, out_name: str | None = None) -> Path:
    """No GPU: hold each clean still, add the same HUD/cards/stitch. A preview of the cut, not the motion."""
    root = Path(root)
    ensure_episode_tree(root)
    errs = validate_episode(ep, root=root)
    if errs:
        raise EpisodeError("episode invalid:\n- " + "\n- ".join(errs))
    canvas = canvas_for(ep)
    raw = root / "raw-stills"
    raw.mkdir(parents=True, exist_ok=True)
    prev_still: Path | None = None
    for beat in ep.get("beats") or []:
        if is_ui_beat(beat):
            continue  # frozen from the previous held still by finish_episode
        still = beat.get("still")
        if still:
            prev_still = root / str(still)
        if prev_still is None:
            raise EpisodeError(f"{beat['id']}: stills preview needs a still on or before this beat")
        staged = root / "input" / f"{beat['id']}-preview.jpg"
        stage_still(prev_still, staged, canvas)
        still_clip(staged, raw / f"{beat['id']}.mp4", seconds=seconds_per_beat, canvas=canvas)
    return finish_episode(ep, root, raw_dir=raw, out_name=out_name or f"{ep['slug']}-stills-preview.mp4", apply_trim=False)


def plan_lines(ep: dict[str, Any], root: Path | str | None = None) -> list[str]:
    """One line per beat for `check`: source, window, props, HUD flags, reuse availability."""
    lines: list[str] = []
    for beat in ep.get("beats") or []:
        hud = beat.get("hud") or {}
        start, seconds = beat_window(ep, beat)
        src = beat_source(beat)
        note = ""
        if beat.get("reuse"):
            path = reuse_source(ep, beat, Path(root)) if root is not None else None
            state = "on disk" if path is not None and path.is_file() else ("missing → render" if beat_renders(beat) else "missing, no still")
            note = f" reuse {beat['reuse']} ({state})"
        flags = []
        if not hud.get("visible", True):
            flags.append("cutscene")
        if hud.get("complete"):
            flags.append("complete")
        if beat.get("speech"):
            flags.append(f"{len(beat['speech'])} lines")
        extras = extra_lora_entries(beat)
        if extras:
            flags.append("+".join(k for k, _s in extras))
        if src == "t2v":
            flags.append("t2v")
        pack = resolve_beat_camera_pack(ep, beat)
        if pack and src not in ("ui",):
            flags.append(f"{pack}#{gpu_index_map(ep).get(str(beat.get('id') or ''), 0)}")
        if beat.get("steps"):
            flags.append(f"{int(beat['steps'])}step")
        if beat.get("sampler") or beat.get("scheduler"):
            flags.append(f"{beat.get('sampler') or 'euler'}+{beat.get('scheduler') or 'simple'}")
        if uses_last_still(beat):
            flags.append(f"still={beat_still_as(beat)}")
        connect = episode_connect(ep)
        if connect:
            flags.append(connect)
        props = ",".join(beat_props(ep, beat)) if src != "ui" else "menu"
        lines.append(f"{beat['id']:<20} {src:<5} {start:>4.1f}s+{seconds:<4.1f} props[{props}] {' '.join(flags):<18} {hud.get('mission') or ''}{note}")
    return lines


# ---------------------------------------------------------------- CLI

def _usage() -> str:
    return (
        "usage: h3_episode.py <check|prompts|dry-run|stills|finish> <episode.json|dir> [--out DIR] [--fresh] [--start BEAT] [--preset NAME] [--camera PACK] [--connect MODE] [--combat off|on] [--story MODE] [--invite-pose MODE] [--toilet MODE] [--gin MODE] [--tsuno MODE] [--dog MODE] [--species MODE] [--appear LIST] [--scenes LIST]\n"
        "  check    validate + preflight, print prompts summary\n"
        "  prompts  write logs/<beat>.prompt.txt\n"
        "  dry-run  synthetic clips → HUD → stitch (no GPU)\n"
        "  stills   stills-only preview trailer (no GPU)\n"
        "  finish   HUD + cards + stitch over existing raw/*.mp4\n"
        "  --start BEAT  そのカットから先を今の設定で作り直す。空なら最初から。並びに無い id は止まる\n"
        "  --preset speed|balance|quality（迷ったら balance）\n"
        "  --camera side2d|action3d（迷ったら side2d）\n"
        "  --connect t2v|chain|landing（迷ったら t2v=カット。chain=1本目T2V・2本目以降は前の最終フレームからI2V。landing=用意した最終フレームへ着く）\n"
        "  --combat off|on（迷ったら off。on はハイメモリ専用）\n"
        "  --story accept|invite|evade|fight_win|fight_lose（病棟の構成。迷ったら accept）\n"
        "  --invite-pose all_fours|m_open|ride（病棟の誘うポーズ。迷ったら all_fours）\n"
        "  --toilet off|pee|masturbate|tentacle（病棟の道中トイレ。迷ったら off）\n"
        "  --gin off|taken|fuck|invite_doggy（病棟の灰色オプション。迷ったら off）\n"
        "  --tsuno off|accept_stand|invite_stand（病棟の角オプション。迷ったら off）\n"
        "  --dog off|evade|accept|invite_rear|invite_oral（病棟の四つ足。迷ったら off。灰色はオフにしない）\n"
        "  --species off|slime|anthro（病棟の異種。迷ったら off。スライムとケモノは同時に出ない）\n"
        "  --appear miki,rei,kana,shino（病棟の登場。外した名前はシーンごと飛ばす）\n"
        "  --scenes miki=evade,rei=invite_ride,...（病棟のシーンごと。inherit は 5番に従う。戦い構成は無視）\n"
        "  --rei-mast skip|stand|back（レイ脱出の合間おな。迷ったら skip）\n"
        "  --rei-toilet ta|tb|tc（レイ脱出の糞トイレ。迷ったら ta）\n"
        "  --rei-beast accept|invite|evade（レイ脱出の敵1。迷ったら accept）\n"
        "  --rei-moth tail|mouth（レイ脱出の蛾女。迷ったら tail）\n"
        "  --rei-attack rei|her（レイ脱出の襲う側。迷ったら rei）\n"
        "  --rei-kiss off|on（レイ脱出のキス。迷ったら off）\n"
        "  --rei-oral skip|her|rei（レイ脱出の口。迷ったら skip）\n"
        "  --rei-pose fours|wall|straddle|supine（レイ脱出の体位は動き。迷ったら fours）\n"
    )


def _resolve_paths(arg: str) -> tuple[Path, Path]:
    p = Path(arg)
    if p.is_dir():
        return p / "episode.json", p
    return p, p.parent


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) < 2:
        print(_usage())
        return 2
    cmd, target = args[0], args[1]
    opts = args[2:]
    out_dir = None
    fresh = "--fresh" in opts
    start_at = None
    preset = None
    camera = None
    connect = None
    combat = None
    story = None
    invite_pose = None
    toilet = None
    gin = None
    tsuno = None
    dog = None
    species = None
    appear = None
    scenes = None
    rei_mast = None
    rei_toilet = None
    rei_beast = None
    rei_moth = None
    rei_attack = None
    rei_kiss = None
    rei_oral = None
    rei_pose = None
    appearance = None
    if "--out" in opts:
        out_dir = Path(opts[opts.index("--out") + 1])
    if "--start" in opts:
        start_at = opts[opts.index("--start") + 1]
    if "--preset" in opts:
        preset = opts[opts.index("--preset") + 1]
    if "--camera" in opts:
        camera = opts[opts.index("--camera") + 1]
    if "--connect" in opts:
        connect = opts[opts.index("--connect") + 1]
    if "--combat" in opts:
        combat = opts[opts.index("--combat") + 1]
    if "--story" in opts:
        story = opts[opts.index("--story") + 1]
    if "--invite-pose" in opts:
        invite_pose = opts[opts.index("--invite-pose") + 1]
    if "--toilet" in opts:
        toilet = opts[opts.index("--toilet") + 1]
    if "--gin" in opts:
        gin = opts[opts.index("--gin") + 1]
    if "--tsuno" in opts:
        tsuno = opts[opts.index("--tsuno") + 1]
    if "--dog" in opts:
        dog = opts[opts.index("--dog") + 1]
    if "--species" in opts:
        species = opts[opts.index("--species") + 1]
    if "--appear" in opts:
        appear = opts[opts.index("--appear") + 1]
    if "--scenes" in opts:
        scenes = opts[opts.index("--scenes") + 1]
    if "--rei-mast" in opts:
        rei_mast = opts[opts.index("--rei-mast") + 1]
    if "--rei-toilet" in opts:
        rei_toilet = opts[opts.index("--rei-toilet") + 1]
    if "--rei-beast" in opts:
        rei_beast = opts[opts.index("--rei-beast") + 1]
    if "--rei-moth" in opts:
        rei_moth = opts[opts.index("--rei-moth") + 1]
    if "--rei-attack" in opts:
        rei_attack = opts[opts.index("--rei-attack") + 1]
    if "--rei-kiss" in opts:
        rei_kiss = opts[opts.index("--rei-kiss") + 1]
    if "--rei-oral" in opts:
        rei_oral = opts[opts.index("--rei-oral") + 1]
    if "--rei-pose" in opts:
        rei_pose = opts[opts.index("--rei-pose") + 1]
    if "--appearance" in opts:
        appearance = opts[opts.index("--appearance") + 1]
    ep_path, src_root = _resolve_paths(target)
    ep = load_episode(ep_path)
    ep = prepare_episode(
        ep,
        connect_override=connect,
        camera_pack_override=camera,
        preset_override=preset,
        combat_override=combat,
        story_override=story,
        invite_pose_override=invite_pose,
        toilet_override=toilet,
        gin_override=gin,
        tsuno_override=tsuno,
        dog_override=dog,
        species_override=species,
        appear_override=appear,
        scenes_override=scenes,
        rei_mast_override=rei_mast,
        rei_toilet_override=rei_toilet,
        rei_beast_override=rei_beast,
        rei_moth_override=rei_moth,
        rei_attack_override=rei_attack,
        rei_kiss_override=rei_kiss,
        rei_oral_override=rei_oral,
        rei_pose_override=rei_pose,
        appearance_override=appearance,
    )
    work = out_dir or src_root
    if out_dir and out_dir.resolve() != src_root.resolve():
        ensure_episode_tree(out_dir)
        if not (out_dir / "episode.json").is_file():
            shutil.copy2(ep_path, out_dir / "episode.json")
        for rel in episode_assets(ep):
            dest = out_dir / rel
            if not dest.is_file() and (src_root / rel).is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_root / rel, dest)
    if cmd == "check":
        errs = preflight(ep, work)
        print("\n".join(plan_lines(ep, work)))
        cs = card_seconds(ep)
        cards_note = " + ".join(f"{k} {v:g}s" for k, v in cs.items() if v)
        ckpt = episode_checkpoint(ep)
        print(
            f"lane {episode_lane(ep)} | checkpoint {ckpt} ({CHECKPOINTS[ckpt]['file']}) | "
            f"tone {episode_tone(ep)} | connect {episode_connect(ep) or '-'} | "
            f"camera {episode_camera_pack(ep, camera) or '-'} | "
            f"preset {preset or (ep.get('render') or {}).get('preset') or 'fast'} | "
            f"cards: {cards_note or 'none'} | expected ≈ {expected_duration(ep):.1f}s"
        )
        if errs:
            print("\n".join("ERR " + e for e in errs))
            return 1
        gpu = sum(1 for b in ep.get("beats") or [] if beat_renders(b) and not (b.get("reuse") and reuse_source(ep, b, Path(work)) and reuse_source(ep, b, Path(work)).is_file()))
        print("preflight ok:", ep.get("slug"), f"{len(ep.get('beats') or [])} beats", f"{gpu} to render", canvas_for(ep), "→", output_size_for(ep))
        return 0
    if cmd == "prompts":
        trig = PRESETS[canonical_preset(str(preset or (ep.get("render") or {}).get("preset") or "fast"))]["trigger"]
        for p in write_prompts(ep, Path(work) / "logs", trigger=trig):
            print(p)
        return 0
    if cmd == "dry-run":
        final = run_episode(
            ep,
            work,
            dry_run=True,
            fresh=fresh,
            start_at=start_at,
            preset_override=preset,
            camera_pack_override=camera,
            connect_override=connect,
        )
        print(final, f"{probe_duration(final):.2f}s")
        return 0
    if cmd == "stills":
        final = stills_trailer(ep, work)
        print(final, f"{probe_duration(final):.2f}s")
        return 0
    if cmd == "finish":
        final = finish_episode(ep, work)
        print(final, f"{probe_duration(final):.2f}s")
        return 0
    print(_usage())
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
