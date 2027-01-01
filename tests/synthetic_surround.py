"""Deterministic synthetic scanner surrounds. No live media or measurements."""

import random

from PIL import Image, ImageOps


def textured_backing(size, seed):
    """Model mild backing variation separately from flat editor fill."""
    noise = Image.frombytes("L", size, random.Random(seed).randbytes(size[0] * size[1]))
    return ImageOps.colorize(noise, (192, 201, 209), (204, 213, 221))


def scanner_surround(card, inset, seed):
    size = card.width + 2 * inset, card.height + 2 * inset
    page = textured_backing(size, seed)
    page.paste(card, (inset, inset))
    return page
