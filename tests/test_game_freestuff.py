# -*- coding: utf-8 -*-
from pathlib import Path

from switch_hub import game_freestuff as gf


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_epic_and_steam_parsing_and_report(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(gf, "GAMES_STATE_FILE", tmp_path / "games_state.json")

    epic_payload = {
        "data": {
            "Catalog": {
                "searchStore": {
                    "elements": [
                        {
                            "id": "epic-1",
                            "title": "Free Epic Game",
                            "offerMappings": [{"pageSlug": "free-epic-game"}],
                            "price": {"totalPrice": {"discountPrice": 0, "fmtPrice": {"originalPrice": "¥68"}}},
                            "promotions": {
                                "promotionalOffers": [
                                    {
                                        "promotionalOffers": [
                                            {
                                                "discountSetting": {"discountPercentage": 0},
                                                "startDate": "2020-01-01T00:00:00.000Z",
                                                "endDate": "2099-01-01T00:00:00.000Z",
                                            }
                                        ]
                                    }
                                ]
                            },
                        },
                        {
                            "id": "epic-2",
                            "title": "Upcoming Epic Game",
                            "productSlug": "upcoming-epic",
                            "price": {"totalPrice": {"discountPrice": 100, "fmtPrice": {"originalPrice": "¥99"}}},
                            "promotions": {
                                "upcomingPromotionalOffers": [
                                    {"promotionalOffers": [{"discountSetting": {"discountPercentage": 0}}]},
                                    {"promotionalOffers": [{"discountSetting": {"discountPercentage": 0}}]},
                                ]
                            },
                        },
                    ]
                }
            }
        }
    }

    steam_search_payload = {
        "items": [{"name": "Free Steam Game", "logo": "https://cdn.akamai.steamstatic.com/steam/apps/123456/capsule.jpg"}]
    }
    steam_app_payload = {
        "123456": {
            "success": True,
            "data": {
                "name": "Free Steam Game",
                "is_free": False,
                "price_overview": {"discount_percent": 100, "final": 0, "initial_formatted": "¥42"},
            },
        }
    }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            if "epicgames.com" in url:
                return _FakeResp(epic_payload)
            if "search/results" in url:
                return _FakeResp(steam_search_payload)
            if "appdetails" in url:
                return _FakeResp(steam_app_payload)
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(gf.httpx, "Client", _FakeClient)

    info = gf.check_all_free_games()
    assert len(info["epic"]["current"]) == 1
    assert info["epic"]["current"][0]["title"] == "Free Epic Game"
    # Verify upcoming is deduplicated across multiple promotion groups
    assert len(info["epic"]["upcoming"]) == 1
    assert len(info["steam"]["current"]) == 1
    assert info["steam"]["current"][0]["id"] == "123456"

    report = gf.format_games_report(info)
    assert "Free Epic Game" in report
    assert "Free Steam Game" in report
    assert "Upcoming Epic Game" in report
