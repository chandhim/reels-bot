"""YouTube counts days in Pacific time, so a video's first views can fall on the day before its UTC publish date."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.youtube import YouTubeClient


@pytest.mark.parametrize(
    ("published", "start"),
    [("2026-12-23T04:32:00Z", "2026-12-22"), ("2027-01-01T01:00:00Z", "2026-12-31"), ("", "2020-01-01")],
)
def test_the_first_evenings_views_are_counted(tmp_path: Path, published: str, start: str) -> None:
    client = YouTubeClient(TokenStore(tmp_path), None)
    data: Any = MagicMock()
    data.videos().list().execute.return_value = {
        "items": [{"statistics": {"viewCount": "7"}, "snippet": {"publishedAt": published}}]
    }
    analytics: Any = MagicMock()
    analytics.reports().query().execute.return_value = {"rows": [[66.5]]}
    client._service, client._analytics = data, analytics

    metrics = client.metrics("abc")

    assert analytics.reports().query.call_args.kwargs["startDate"] == start
    assert (metrics.views, metrics.avg_view_pct) == (7, 66.5)
