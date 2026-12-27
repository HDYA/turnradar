"""Optional, local font rendering for large text in fixed-cell terminals."""

from contextlib import ExitStack
from functools import lru_cache


@lru_cache(maxsize=1)
def _renderer():
    # No display server or terminal-specific escape sequences are needed.
    try:
        import ctypes as c
        lib = c.CDLL("libpangocairo-1.0.so.0")
    except (ImportError, OSError):
        return None

    ptr, integer = c.c_void_p, c.c_int
    try:
        for name, result, *args in (
            ("cairo_image_surface_create_for_data", ptr, ptr, integer, integer, integer, integer),
            ("cairo_create", ptr, ptr),
            ("cairo_set_source_rgb", None, ptr, c.c_double, c.c_double, c.c_double),
            ("cairo_move_to", None, ptr, c.c_double, c.c_double),
            ("cairo_surface_flush", None, ptr),
            ("cairo_surface_destroy", None, ptr),
            ("cairo_destroy", None, ptr),
            ("pango_cairo_create_layout", ptr, ptr),
            ("pango_cairo_show_layout", None, ptr, ptr),
            ("pango_font_description_from_string", ptr, c.c_char_p),
            ("pango_font_description_free", None, ptr),
            ("pango_layout_set_font_description", None, ptr, ptr),
            ("pango_layout_set_text", None, ptr, c.c_char_p, integer),
            ("pango_layout_set_width", None, ptr, integer),
            ("pango_layout_set_ellipsize", None, ptr, integer),
            ("pango_layout_is_ellipsized", integer, ptr),
            ("pango_layout_get_unknown_glyphs_count", integer, ptr),
            ("pango_layout_get_pixel_extents", None, ptr, ptr, ptr),
            ("g_object_unref", None, ptr),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = result, args
    except AttributeError:
        return None

    def draw(text, columns, lines, suffix):
        # Each Braille cell encodes two columns of four dots. Cairo A8 needs
        # a four-byte aligned stride, including when the cell count is odd.
        w, h = columns * 2, lines * 4
        stride = (w + 3) & ~3
        pixels = (c.c_ubyte * (stride * h))()
        with ExitStack() as stack:
            surface = lib.cairo_image_surface_create_for_data(pixels, 2, w, h, stride)
            stack.callback(lib.cairo_surface_destroy, surface)
            ctx = lib.cairo_create(surface)
            stack.callback(lib.cairo_destroy, ctx)
            layout = lib.pango_cairo_create_layout(ctx)
            stack.callback(lib.g_object_unref, layout)
            lib.pango_layout_set_text(layout, text.encode(), -1)
            lib.pango_layout_set_width(layout, w * 1024)
            lib.pango_layout_set_ellipsize(layout, 1 if suffix else 3)  # START or END
            ink = (integer * 4)()
            for size in range(h, 7, -1):
                font = lib.pango_font_description_from_string(f"Sans {size}px".encode())
                lib.pango_layout_set_font_description(layout, font)
                lib.pango_font_description_free(font)
                lib.pango_layout_get_pixel_extents(layout, ink, None)
                x, y, width, height = ink
                # Give long titles a chance to fit before shortening them.
                if height <= h and width <= w and (size <= 12 or not lib.pango_layout_is_ellipsized(layout)):
                    break
            else:
                return ()
            if not width or lib.pango_layout_get_unknown_glyphs_count(layout):
                return ()
            lib.cairo_move_to(ctx, -x, (h - height) // 2 - y)
            lib.cairo_set_source_rgb(ctx, 1, 1, 1)
            lib.pango_cairo_show_layout(ctx, layout)
            lib.cairo_surface_flush(surface)
        return _dots(pixels, stride, width, h)

    return draw


def _dots(pixels, stride, width, height):
    offsets = (0, stride, 2 * stride, 1, stride + 1, 2 * stride + 1, 3 * stride, 3 * stride + 1)
    result = []
    for y in range(0, height, 4):
        row = []
        for x in range(0, width, 2):
            i = y * stride + x
            bits = sum(1 << k for k, offset in enumerate(offsets) if pixels[i + offset] >= 96)
            row.append(chr(0x2800 + bits) if bits else " ")
        result.append("".join(row).rstrip())
    return tuple(result)


@lru_cache(maxsize=128)
def lettering(text, columns, lines, *, suffix=False):
    draw = _renderer()
    return draw(text, min(columns, 256), lines, suffix) if draw else ()
