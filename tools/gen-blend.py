#!/usr/bin/env python3
"""
SwanStationUWP - accurate blending (SHADER_BLEND) for the core's Direct3D 11 renderer.

The Vulkan renderer of the core (PSSwanStation) blends semi-transparent pixels in the fragment shader, in the console's own
arithmetic, with the video memory as a storage image. This is the same for Direct3D 11: the shaders of
data/shaders/d3d_common/batch_*.ps.hlsl are copied with their colour output replaced by a read-modify-write of the video
memory through a rasterizer-ordered view (ROV), which keeps the drawing order of overlapping pixels. The copies are
compiled with fxc into src/common/d3d_common/embedded_dxbc/ and listed in embedded_blend_blobs.inc, which
src/common/d3d_common/embedded_blend.cpp includes.

    python tools/gen-blend.py <core dir> [--fxc PATH]

Run tools/gen-mmpx-hlsl.py first (it writes the MMPX templates). Built blobs are kept: a variant is built again only
when its template or this script is newer.
SPDX-License-Identifier: GPL-3.0-or-later
"""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
from pathlib import Path

# index = what embedded_blend.cpp's picker uses
FAMILIES = ["untextured", "nearest", "bilinear", "jinc2", "xbr", "mmpx", "mmpx30", "mmpx32"]
TEXTURE_MODES = [
    ("p0r0", []),
    ("p0r1", ["RAW_TEXTURE=1"]),
    ("p4r0", ["PALETTE_4_BIT=1"]),
    ("p4r1", ["PALETTE_4_BIT=1", "RAW_TEXTURE=1"]),
    ("p8r0", ["PALETTE_8_BIT=1"]),
    ("p8r1", ["PALETTE_8_BIT=1", "RAW_TEXTURE=1"]),
]

ROV_CODE = """
// ---- accurate blending (tools/gen-blend.py): the pixel is written by the shader ----------------------------
RasterizerOrderedTexture2D<float4> u_vram_image : register(u0);

// write the pixel: icolor is 5-bit (8-bit in true colour), blend mixes it with the old pixel, oalpha is the mask bit,
// ialpha is below 1 at a filtered texture's edge (the result is mixed with the old pixel by it).
void ShaderBlendPixel(uint2 pos, uint3 icolor, bool blend, float oalpha, float ialpha)
{
  float4 bg = u_vram_image[pos];
  if (u_check_mask != 0u && bg.a >= 0.5)
    return;
  uint maxv = (u_true_color != 0u) ? 255u : 31u;
  uint3 r = min(icolor, uint3(maxv, maxv, maxv));
  if (blend)
  {
    uint3 b = uint3(round(bg.rgb * float(maxv)));
    if (u_transparency_mode == 0u)
      r = (b + r) >> 1;
    else if (u_transparency_mode == 1u)
      r = min(b + r, uint3(maxv, maxv, maxv));
    else if (u_transparency_mode == 2u)
      r = uint3(max(int3(b) - int3(r), int3(0, 0, 0)));
    else
      r = min(b + (r >> 2), uint3(maxv, maxv, maxv));
  }
  float3 rc = float3(r) / float(maxv);
  if (ialpha < 1.0)
    rc = lerp(bg.rgb, rc, ialpha);
  u_vram_image[pos] = float4(rc, oalpha);
}

"""


def transform(src, textured):
    # the constant buffer: the fields the blend reads (offsets 64 and 68 of the core's BatchUBOData)
    m = re.search(r"^(\s*)uint\s+u_render_mode;\s*$", src, re.M)
    if not m:
        raise SystemExit("no u_render_mode in the cbuffer")
    src = src[:m.end()] + "\n  uint  u_transparency_mode;\n  uint  u_check_mask;" + src[m.end():]
    # the ROV and its function go after the cbuffer
    close = src.index("};", m.end()) + 2
    src = src[:close] + "\n" + ROV_CODE + src[close:]
    # outputs: none (the render target is not bound, the ROV is the output), no depth
    src, n = re.subn(r",\s*\n\s*out float o_depth : SV_Depth,\s*\n\s*out float4 o_col0 : SV_Target0\s*\n#if USE_DUAL_SOURCE\s*\n\s*, out float4 o_col1 : SV_Target1\s*\n#endif\s*\n\s*\)",
                     "\n  )", src)
    if n == 0:
        src, n = re.subn(r"in float4 v_pos : SV_Position,\s*\n\s*out float o_depth : SV_Depth,\s*\n\s*out float4 o_col0 : SV_Target0\s*\n#if USE_DUAL_SOURCE\s*\n\s*, out float4 o_col1 : SV_Target1\s*\n#endif\s*\n\s*\)",
                         "in float4 v_pos : SV_Position\n  )", src)
    if n != 1:
        raise SystemExit("the main() signature did not match")
    # the output section, from where the colour is written to the end of main
    end = re.search(r"^\s*o_depth = .*;\s*$", src, re.M)
    if not end:
        raise SystemExit("no o_depth write")
    if textured:
        start = re.search(r"^\s*if \(u_render_mode != 0u\)\s*\n\s*\{\s*\n\s*if \(semitransparent\)", src, re.M)
        blend = "(u_render_mode != 0u) && semitransparent"
    else:
        start = re.search(r"^\s*o_col0 = float4\(color, oalpha\);\s*$", src, re.M)
        blend = "(u_render_mode != 0u)"
    if not start or start.start() > end.start():
        raise SystemExit("the colour output section was not found")
    call = "  ShaderBlendPixel(uint2(v_pos.xy), icolor, %s, oalpha, ialpha);\n" % blend
    return src[:start.start()] + call + src[end.end():].lstrip("\n")


def hlsl_name(fam):
    return "batch_untextured" if fam == "untextured" else "batch_textured_%s" % fam


def write_hlsl(hlsl_dir):
    for fam in FAMILIES:
        src_path = hlsl_dir / (hlsl_name(fam) + ".ps.hlsl")
        out = transform(src_path.read_text(encoding="utf-8"), fam != "untextured")
        dst = hlsl_dir / (hlsl_name(fam) + "_blend.ps.hlsl")
        text = "// Autogenerated by tools/gen-blend.py from %s.ps.hlsl.\n%s" % (hlsl_name(fam), out)
        if not dst.exists() or dst.read_text(encoding="utf-8") != text:
            dst.write_text(text, encoding="utf-8", newline="\n")


def find_fxc(given):
    if given:
        return given
    if os.environ.get("FXC"):
        return os.environ["FXC"]
    kits = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    found = sorted(kits.glob("*/x64/fxc.exe"), reverse=True)
    if not found:
        sys.exit("fxc.exe was not found: install the Windows 10 SDK.")
    return str(found[0])


def variants():
    """(family, name, defines). Untextured: no texture mode; nearest: no BinAlpha."""
    for fam in FAMILIES:
        for ti, (tm_name, tm_defs) in enumerate(TEXTURE_MODES):
            if fam == "untextured" and ti > 0:
                continue
            for persp in (0, 1):
                for binalpha in (0, 1):
                    if fam in ("untextured", "nearest") and binalpha:
                        continue
                    name = "batch_%s_blend_ps_%s_n%d_b%d" % (fam, tm_name, persp, binalpha)
                    defs = ([] if fam == "untextured" else list(tm_defs)) + ["SHADER_BLEND=1", "USE_DUAL_SOURCE=0"]
                    if persp:
                        defs.append("NOPERSP=1")
                    if binalpha:
                        defs.append("BINALPHA=1")
                    yield fam, name, defs


def build_one(fxc, hlsl_dir, inc_dir, script_time, fam, name, defs):
    hlsl = hlsl_dir / (hlsl_name(fam) + "_blend.ps.hlsl")
    inc = inc_dir / (name + ".inc")
    if inc.exists() and inc.stat().st_mtime > max(hlsl.stat().st_mtime, script_time):
        return False
    dxbc = inc_dir / (name + ".dxbc.tmp")
    cmd = [fxc, "/T", "ps_5_0", "/E", "main", "/O3", "/nologo", "/Fo", str(dxbc), str(hlsl)] + ["/D" + d for d in defs]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not dxbc.exists():
        sys.stderr.write("fxc failed for %s:\n%s%s\n" % (name, result.stdout, result.stderr))
        sys.exit(1)
    data = dxbc.read_bytes()
    dxbc.unlink()
    if data[:4] != b"DXBC":
        sys.exit("%s: fxc's output is not DXBC" % name)
    lines = ["// Autogenerated by tools/gen-blend.py from data/shaders/d3d_common/%s_blend.ps.hlsl.\n" % hlsl_name(fam),
             "// fxc /T ps_5_0 /E main /O3 %s\n\n" % " ".join("/D" + d for d in defs),
             "const uint8_t k_%s[] = {\n" % name]
    for i in range(0, len(data), 16):
        lines.append("  " + ", ".join("0x%02x" % b for b in data[i:i + 16]) + ",\n")
    lines.append("};\nconst size_t k_%s_size_bytes = sizeof(k_%s);\n" % (name, name))
    inc.write_text("".join(lines), encoding="utf-8", newline="\n")
    return True


def sym(fam, tm_name, persp, binalpha):
    # untextured has one texture mode; nearest and untextured have no BinAlpha variant: they share the b0 blob
    if fam == "untextured":
        tm_name = "p0r0"
    if fam in ("untextured", "nearest"):
        binalpha = 0
    return "k_batch_%s_blend_ps_%s_n%d_b%d" % (fam, tm_name, persp, binalpha)


def write_list(inc_dir):
    out = ["// Autogenerated by tools/gen-blend.py. Included by embedded_blend.cpp.\n\n"]
    for _, name, _ in variants():
        out.append('#include "embedded_dxbc/%s.inc"\n' % name)
    out.append("\n// [family: " + ", ".join(FAMILIES) + "][texture mode: p0r0, p0r1, p4r0, p4r1, p8r0, p8r1][NOPERSP][BINALPHA]\n")
    out.append("static const Bytecode k_blend_blobs[%d][6][2][2] = {\n" % len(FAMILIES))
    for fam in FAMILIES:
        out.append("  {\n")
        for tm_name, _ in TEXTURE_MODES:
            out.append("    {\n")
            for persp in (0, 1):
                cells = ["{%s, %s_size_bytes}" % ((sym(fam, tm_name, persp, b),) * 2) for b in (0, 1)]
                out.append("      {" + ", ".join(cells) + "},\n")
            out.append("    },\n")
        out.append("  },\n")
    out.append("};\n")
    (inc_dir / "embedded_blend_blobs.inc").write_text("".join(out), encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("core")
    parser.add_argument("--fxc")
    args = parser.parse_args()
    core = Path(args.core)
    hlsl_dir = core / "data" / "shaders" / "d3d_common"
    inc_dir = core / "src" / "common" / "d3d_common" / "embedded_dxbc"
    fxc = find_fxc(args.fxc)
    write_hlsl(hlsl_dir)
    script_time = Path(__file__).stat().st_mtime
    jobs = list(variants())
    built = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 4))) as pool:
        for r in pool.map(lambda j: build_one(fxc, hlsl_dir, inc_dir, script_time, *j), jobs):
            built += 1 if r else 0
    write_list(inc_dir)
    print("blend shaders: %d of %d built (the rest were up to date)" % (built, len(jobs)))


if __name__ == "__main__":
    main()
