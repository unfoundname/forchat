"""网络/模型层的瞬时错误判断；不重试 400/参数错误。"""
from __future__ import annotations


class ModelStreamError(RuntimeError):
    """The model transport has finished this attempt and its retry policy."""


class IncompleteModelStream(ModelStreamError):
    """A stream ended unsuccessfully after response data had been delivered."""


class RetryableModelStreamError(ModelStreamError):
    """A transport interruption that permits replaying the model request."""


class RetryableIncompleteModelStream(IncompleteModelStream, RetryableModelStreamError):
    """A retryable interruption after uncommitted response data arrived."""


class ModelConnectionLost(RetryableModelStreamError):
    """The model route is offline. Retry this uncommitted step when connectivity returns."""


class IncompleteConnectionLost(RetryableIncompleteModelStream):
    """A connection failed after partial data. Never replay a publicly streamed fragment."""
