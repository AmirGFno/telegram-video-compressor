"""Tests for ffprobe parsing and ffmpeg command planning."""

from __future__ import annotations

from compressor.config import Settings
from compressor.hardware import Encoder
from compressor.transcoder import (
    VideoInfo,
    build_plan,
    format_timestamp,
    parse_ffprobe_output,
)

CPU = Encoder(key="cpu", codec="libx264", label="x264 (پردازشگر)")
NVENC = Encoder(key="nvenc", codec="h264_nvenc", label="NVENC (گرافیک NVIDIA)")
VAAPI = Encoder(
    key="vaapi", codec="h264_vaapi", label="VAAPI (گرافیک)", device="/dev/dri/renderD128"
)
QSV = Encoder(key="qsv", codec="h264_qsv", label="QSV (پردازشگر اینتل)")


def make_info(**overrides) -> VideoInfo:
    defaults = dict(
        duration=60.0,
        width=1920,
        height=1080,
        fps=30.0,
        v_codec="h264",
        a_codec="aac",
        v_bitrate_kbps=8000,
        a_bitrate_kbps=128,
        size_bytes=60_000_000,
        pix_fmt="yuv420p",
        has_video=True,
    )
    defaults.update(overrides)
    return VideoInfo(**defaults)


def make_plan(info: VideoInfo, settings: Settings, encoder: Encoder = CPU, **kwargs):
    return build_plan(
        info,
        settings,
        encoder,
        input_path="/tmp/input.mp4",
        output_path="/tmp/output.mp4",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# ffprobe parsing
# ---------------------------------------------------------------------------


def _ffprobe_json() -> dict:
    return {
        "format": {
            "duration": "60.500000",
            "size": "60000000",
            "bit_rate": "7933884",
        },
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
                "bit_rate": "7800000",
                "avg_frame_rate": "30000/1001",
                "r_frame_rate": "30/1",
                "pix_fmt": "yuv420p",
                "disposition": {"attached_pic": 0},
            },
            {
                "codec_type": "audio",
                "codec_name": "aac",
                "bit_rate": "128000",
            },
        ],
    }


def test_parse_ffprobe_output_basic() -> None:
    info = parse_ffprobe_output(_ffprobe_json(), size_bytes=60_000_000)
    assert info.has_video
    assert info.width == 1920
    assert info.height == 1080
    assert info.v_codec == "h264"
    assert info.a_codec == "aac"
    assert info.duration == 60.5
    assert info.v_bitrate_kbps == 7800
    assert info.a_bitrate_kbps == 128
    assert info.fps is not None and abs(info.fps - 29.97) < 0.01


def test_rotation_swaps_dimensions() -> None:
    data = _ffprobe_json()
    video = data["streams"][0]
    video["width"] = 1080
    video["height"] = 1920
    video["side_data_list"] = [{"rotation": 90}]
    info = parse_ffprobe_output(data, size_bytes=1)
    assert info.width == 1920
    assert info.height == 1080


def test_cover_art_is_not_a_video() -> None:
    data = _ffprobe_json()
    data["streams"] = [
        {
            "codec_type": "video",
            "codec_name": "mjpeg",
            "width": 600,
            "height": 600,
            "disposition": {"attached_pic": 1},
        },
        {"codec_type": "audio", "codec_name": "mp3", "bit_rate": "320000"},
    ]
    info = parse_ffprobe_output(data, size_bytes=1)
    assert not info.has_video
    assert info.a_codec == "mp3"


def test_duration_falls_back_to_stream_duration() -> None:
    data = _ffprobe_json()
    del data["format"]["duration"]
    data["streams"][0]["duration"] = "42.0"
    info = parse_ffprobe_output(data, size_bytes=1)
    assert info.duration == 42.0


def test_unknown_frame_rate_is_none() -> None:
    data = _ffprobe_json()
    data["streams"][0]["avg_frame_rate"] = "0/0"
    data["streams"][0]["r_frame_rate"] = "0/0"
    info = parse_ffprobe_output(data, size_bytes=1)
    assert info.fps is None


# ---------------------------------------------------------------------------
# command planning
# ---------------------------------------------------------------------------


def test_1080p_is_downscaled_and_transcoded(settings: Settings) -> None:
    plan = make_plan(make_info(), settings)
    assert plan.mode == "transcode"
    assert plan.target_height == 720
    cmd = plan.command
    assert cmd[0] == settings.ffmpeg_path
    assert "-vf" in cmd
    assert cmd[cmd.index("-vf") + 1] == "scale=-2:720"
    assert "libx264" in cmd
    assert cmd[cmd.index("-crf") + 1] == "23"
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert "-movflags" in cmd
    assert "+faststart" in cmd
    assert "-progress" in cmd
    assert cmd[cmd.index("-progress") + 1] == "pipe:1"
    assert cmd[-1] == "/tmp/output.mp4"
    # no subtitles/data streams, explicit stream selection
    assert cmd[cmd.index("-map") + 1] == "0:v:0"
    assert "-sn" in cmd and "-dn" in cmd


def test_low_bitrate_720p_uses_stream_copy(settings: Settings) -> None:
    info = make_info(height=720, width=1280, v_bitrate_kbps=900)
    plan = make_plan(info, settings)
    assert plan.mode == "copy"
    assert plan.target_height is None
    assert "-c" in plan.command
    assert plan.command[plan.command.index("-c") + 1] == "copy"
    assert "-c:v" not in plan.command
    assert "-vf" not in plan.command


def test_vp9_is_never_copied(settings: Settings) -> None:
    info = make_info(v_codec="vp9", v_bitrate_kbps=500, height=720)
    plan = make_plan(info, settings)
    assert plan.mode == "transcode"
    assert "libx264" in plan.command


def test_high_fps_forces_transcode_and_fps_filter(settings: Settings) -> None:
    info = make_info(height=720, v_bitrate_kbps=500, fps=120.0)
    plan = make_plan(info, settings)
    assert plan.mode == "transcode"
    cmd = plan.command
    assert cmd[cmd.index("-vf") + 1] == "fps=60"


def test_unknown_video_bitrate_forces_transcode(settings: Settings) -> None:
    info = make_info(v_bitrate_kbps=None, height=480)
    plan = make_plan(info, settings)
    assert plan.mode == "transcode"


def test_no_audio_stream_adds_an(settings: Settings) -> None:
    plan = make_plan(make_info(a_codec=None), settings)
    assert "-an" in plan.command
    assert "-c:a" not in plan.command


def test_high_bitrate_audio_is_reencoded(settings: Settings) -> None:
    plan = make_plan(make_info(a_bitrate_kbps=256), settings)
    cmd = plan.command
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-b:a") + 1] == "128k"


def test_small_video_keeps_resolution(settings: Settings) -> None:
    plan = make_plan(make_info(width=640, height=360, v_bitrate_kbps=4000), settings)
    assert plan.mode == "transcode"
    assert plan.target_height is None
    assert "-vf" not in plan.command


def test_nvenc_command(settings: Settings) -> None:
    plan = make_plan(make_info(), settings, NVENC)
    cmd = plan.command
    assert "h264_nvenc" in cmd
    assert cmd[cmd.index("-cq") + 1] == "25"
    assert cmd[cmd.index("-b:v") + 1] == "0"
    assert "-vaapi_device" not in cmd


def test_qsv_command(settings: Settings) -> None:
    plan = make_plan(make_info(), settings, QSV)
    cmd = plan.command
    assert "h264_qsv" in cmd
    assert cmd[cmd.index("-global_quality") + 1] == "26"


def test_vaapi_command(settings: Settings) -> None:
    plan = make_plan(make_info(), settings, VAAPI)
    cmd = plan.command
    # the device option must precede the input
    assert cmd[cmd.index("-vaapi_device") + 1] == "/dev/dri/renderD128"
    assert cmd.index("-vaapi_device") < cmd.index("-i")
    filters = cmd[cmd.index("-vf") + 1]
    assert "scale=-2:720" in filters
    assert filters.endswith("format=nv12,hwupload")
    assert "h264_vaapi" in cmd
    assert cmd[cmd.index("-qp") + 1] == "28"


def test_vaapi_without_scaling_still_uploads(settings: Settings) -> None:
    info = make_info(width=640, height=480, v_bitrate_kbps=5000)
    plan = make_plan(info, settings, VAAPI)
    filters = plan.command[plan.command.index("-vf") + 1]
    assert filters == "format=nv12,hwupload"


def test_copy_mode_command_shape(settings: Settings) -> None:
    info = make_info(height=720, width=1280, v_bitrate_kbps=600)
    plan = make_plan(info, settings)
    cmd = plan.command
    assert cmd[cmd.index("-i") + 1] == "/tmp/input.mp4"
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert "-movflags" in cmd
    assert cmd[-1] == "/tmp/output.mp4"


# ---------------------------------------------------------------------------
# quality modes and user-chosen resolution
# ---------------------------------------------------------------------------


def test_lossless_mode_uses_low_crf(settings: Settings) -> None:
    info = make_info(v_bitrate_kbps=8000)
    plan = make_plan(info, settings, quality="lossless")
    assert plan.mode == "transcode"
    cmd = plan.command
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-crf") + 1] == str(settings.crf_lossless)
    assert "بدون افت کیفیت" in plan.description


def test_lossless_forces_x264_even_on_gpu_encoders(settings: Settings) -> None:
    plan = make_plan(make_info(v_bitrate_kbps=8000), settings, NVENC, quality="lossless")
    cmd = plan.command
    assert "h264_nvenc" not in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"


def test_lossless_keeps_high_bitrate_audio(settings: Settings) -> None:
    info = make_info(v_bitrate_kbps=8000, a_bitrate_kbps=320)
    standard = make_plan(info, settings)
    lossless = make_plan(info, settings, quality="lossless")
    assert standard.command[standard.command.index("-c:a") + 1] == "aac"
    assert lossless.command[lossless.command.index("-c:a") + 1] == "copy"


def test_requested_height_overrides_default_cap(settings: Settings) -> None:
    # 1080p input: the default cap (720) would scale it down…
    default_plan = make_plan(make_info(), settings)
    assert "scale=-2:720" in default_plan.command[default_plan.command.index("-vf") + 1]

    # …but the user explicitly chose to keep 1080p.
    keep = make_plan(make_info(), settings, target_height=1080)
    assert "-vf" not in keep.command
    assert keep.target_height is None

    down = make_plan(make_info(), settings, target_height=480)
    assert down.command[down.command.index("-vf") + 1] == "scale=-2:480"
    assert down.target_height == 480


def test_native_height_allows_copy_even_above_default(settings: Settings) -> None:
    # Compact 1080p: copying is perfect when the user asked for native height…
    info = make_info(height=1080, width=1920, v_bitrate_kbps=1000)
    native = make_plan(info, settings, target_height=1080)
    assert native.mode == "copy"

    # …while the default 720p target must re-encode to actually downscale.
    default_plan = make_plan(info, settings)
    assert default_plan.mode == "transcode"


def test_never_upscales_a_smaller_video(settings: Settings) -> None:
    info = make_info(width=640, height=480, v_bitrate_kbps=8000)
    plan = make_plan(info, settings, target_height=1080)
    assert "-vf" not in plan.command
    assert plan.target_height is None


def test_lossless_caps_bitrate_at_a_share_of_the_source(settings: Settings) -> None:
    """A CRF-only encode can inflate an already-efficient video; the cap prevents it."""
    info = make_info(v_bitrate_kbps=2000)
    plan = make_plan(info, settings, quality="lossless")
    cmd = plan.command
    cap = int(2000 * settings.lossless_max_ratio)
    assert cmd[cmd.index("-maxrate") + 1] == f"{cap}k"
    assert cmd[cmd.index("-bufsize") + 1] == f"{cap * 2}k"
    assert str(cap) in plan.description


def test_lossless_skips_the_cap_when_bitrate_is_unknown(settings: Settings) -> None:
    plan = make_plan(make_info(v_bitrate_kbps=None), settings, quality="lossless")
    assert "-maxrate" not in plan.command


def test_lossless_re_encodes_instead_of_remuxing_a_compact_file(settings: Settings) -> None:
    # 900 kbps 720p h264/aac: a remux would not shrink it at all.
    info = make_info(height=720, width=1280, v_bitrate_kbps=900)
    assert make_plan(info, settings).mode == "copy"  # standard mode still remuxes
    lossless = make_plan(info, settings, quality="lossless", target_height=720)
    assert lossless.mode == "transcode"


def test_lossless_remuxes_sources_that_are_already_tiny(settings: Settings) -> None:
    info = make_info(height=360, width=640, v_bitrate_kbps=300)
    plan = make_plan(info, settings, quality="lossless", target_height=360)
    assert plan.mode == "copy"


# ---------------------------------------------------------------------------
# trimming (a setting of the compression job, not a separate action)
# ---------------------------------------------------------------------------


def test_trim_seeks_and_limits_the_clip(settings: Settings) -> None:
    plan = make_plan(make_info(), settings, quality="lossless", trim_start=5.0, trim_end=15.0)
    cmd = plan.command
    assert cmd[cmd.index("-ss") + 1] == "5.000"
    assert cmd[cmd.index("-t") + 1] == "10.000"  # duration, not the end timestamp
    assert "برش 00:05 – 00:15" in plan.description
    assert plan.expected_seconds == 10.0  # progress uses the clip length


def test_trim_never_uses_the_remux_shortcut(settings: Settings) -> None:
    # A compact h264 file would be remuxed untouched without a trim…
    info = make_info(height=720, width=1280, v_bitrate_kbps=900)
    assert make_plan(info, settings).mode == "copy"
    # …but «فشرده‌سازی» after a trim always really compresses the clip.
    trimmed = make_plan(info, settings, quality="lossless", trim_start=1.0, trim_end=4.0)
    assert trimmed.mode == "transcode"
    assert trimmed.command[trimmed.command.index("-c:v") + 1] == "libx264"


def test_trim_honours_quality_and_resolution(settings: Settings) -> None:
    plan = make_plan(
        make_info(),
        settings,
        quality="standard",
        target_height=480,
        trim_start=0.0,
        trim_end=30.0,
    )
    cmd = plan.command
    assert cmd[cmd.index("-crf") + 1] == str(settings.crf)
    assert "scale=-2:480" in cmd[cmd.index("-vf") + 1]
    assert plan.target_height == 480


def test_no_trim_means_no_seek(settings: Settings) -> None:
    plan = make_plan(make_info(), settings, quality="lossless")
    assert "-ss" not in plan.command
    assert plan.expected_seconds is None


def test_format_timestamp_for_captions() -> None:
    assert format_timestamp(0) == "00:00"
    assert format_timestamp(95.9) == "01:35"
    assert format_timestamp(3725) == "01:02:05"
