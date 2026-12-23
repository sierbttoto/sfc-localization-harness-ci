# Generic SNES glyph renderer

The generic font module separates font rendering from SNES planar byte encoding.
Existing tiles.py 2bpp helpers remain supported; sfcloc.font.renderer adds
validated 1/2/4bpp 8x8 and 16x16 glyph support.

Install optional font dependencies:

    python -m pip install -e ".[font]"

## Example

    from sfcloc.font.renderer import GlyphRenderer

    renderer = GlyphRenderer({
        "path": ["fonts/NotoSansCJK-Regular.ttc", "fonts/fallback.ttf"],
        "ttc_index": 0,
        "cell": 16,
        "bpp": 2,
        "ink": 1,
        "tile_order": "tl,tr,bl,br",
        "offset": [1, 0],
        "size": 14,
    })

    if not renderer.has("繁"):
        raise ValueError("font does not contain 繁")
    result = renderer.verify_roundtrip("繁")
    assert result["ok"]
    glyph_data = renderer.render_encode("繁")

tile_order is the physical order of the four 8x8 quadrants for 16x16 glyphs.
The default is tl,tr,bl,br; select the order only after verifying the target game's
tile layout. 8x8 glyphs always contain one tile.

The ink option maps every foreground pixel to one SNES palette index. It must
fit the selected bit depth (1..1 for 1bpp, 1..3 for 2bpp, 1..15 for 4bpp).
This renderer is for monochrome glyph masks, not multicolour sprites.

## Evidence and safety

- Unicode coverage is checked using the selected font's best cmap.
- Font rendering is a host-side preview; it does not prove in-game glyph readability.
- The codec supports 1/2/4bpp SNES planar tile storage and has explicit tile ordering.
- verify_roundtrip proves bitmap -> planar bytes -> bitmap identity for the host renderer.
- A game-specific adapter must still establish the game's glyph dimensions, palette,
  tile order, code mapping, VRAM loader and actual runtime rendering.
- The renderer has no ROM-writing functionality.
