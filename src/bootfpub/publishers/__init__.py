"""Publicadores de contenido hacia redes sociales."""

from bootfpub.publishers.facebook_graph import (
    FacebookPagePublisher,
    FacebookPublishError,
)

__all__ = ["FacebookPagePublisher", "FacebookPublishError"]
