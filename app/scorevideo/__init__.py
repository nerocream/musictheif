"""Optical reading of digitally displayed piano staves. No models on import."""


def locate(samples):
    from .detect import regions
    return regions(samples)
