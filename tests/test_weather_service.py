import json
from unittest.mock import MagicMock, mock_open, patch
from datetime import datetime, timezone
import pytest
from fastapi import HTTPException

import requests

# Replace 'weather_service' with the actual filename/module path of your code
from services.weather_service import WeatherService, _fetch_open_meteo_coords, MET_OFFICE_URL, MET_OFFICE_OBS_API_KEY

@pytest.fixture
def service():
    """Return a WeatherService instance with preloaded weather codes."""
    WeatherService.WEATHER_CODES = None
    mock_codes = json.dumps({"1": "Sunny day", "7": "Cloudy", "12": "Light rain"})
    with patch("builtins.open", mock_open(read_data=mock_codes)):
        return WeatherService()

@pytest.fixture(autouse=True)
def reset_caches():
    """Clear class-level weather codes and lru_cache before each test."""
    WeatherService.WEATHER_CODES = None
    _fetch_open_meteo_coords.cache_clear()
    yield


@pytest.fixture
def sample_weather_codes():
    return {"0": "Clear night", "1": "Sunny day", "7": "Cloudy"}


@pytest.fixture
def service(sample_weather_codes):
    """Initialize WeatherService with mocked weather_codes.json."""
    mock_data = json.dumps(sample_weather_codes)
    with patch("builtins.open", mock_open(read_data=mock_data)):
        return WeatherService()

@pytest.fixture
def weather_service():
    service = WeatherService()
    service.get_location_coordinates = MagicMock(return_value=(53.2581, -2.5182))
    service.get_weather_code = MagicMock(return_value="Sunny day")
    service._format_metric = MagicMock(
        side_effect=lambda val, unit="": f"{val}{unit}" if val is not None else "N/A"
    )
    return service


@pytest.fixture
def mock_nearest_sites():
    return [{"geohash": "gcw2j", "area": "Northwich"}]


@pytest.fixture
def mock_observations():
    return [
        {
            "datetime": "2026-12-02T11:00:00Z",
            "weather_code": 1,
            "temperature": 8.5,
            "wind_speed": 12,
            "wind_direction": "SW",
            "wind_gust": 20,
            "humidity": 78,
            "visibility": 10000,
        },
        {
            "datetime": "2026-12-02T12:00:00Z",
            "weather_code": 3,
            "temperature": 9.2,
            "wind_speed": 14,
            "wind_direction": "W",
            "wind_gust": 22,
            "humidity": 75,
            "visibility": 12000,
        },
    ]

# ==========================================
# 1. Initialization & Weather Code Lookup
# ==========================================

def test_load_weather_codes_success(service, sample_weather_codes):
    assert WeatherService.WEATHER_CODES == sample_weather_codes
    assert service.get_weather_code("1") == "Sunny day"
    assert service.get_weather_code(7) == "Cloudy"
    assert service.get_weather_code("999") == "Unknown code"


def test_load_weather_codes_caches_at_class_level(sample_weather_codes):
    mock_data = json.dumps(sample_weather_codes)
    with patch("builtins.open", mock_open(read_data=mock_data)) as mocked_file:
        svc1 = WeatherService()
        svc2 = WeatherService()
        assert svc1.WEATHER_CODES == svc2.WEATHER_CODES
        mocked_file.assert_called_once()


@pytest.mark.parametrize(
    "side_effect,read_data",
    [
        (FileNotFoundError("File missing"), None),
        (OSError("Permission denied"), None),
        (None, "{bad json"),
    ],
)
def test_load_weather_codes_errors_fallback_to_empty_dict(side_effect, read_data):
    if side_effect:
        patcher = patch("builtins.open", side_effect=side_effect)
    else:
        patcher = patch("builtins.open", mock_open(read_data=read_data))

    with patcher:
        svc = WeatherService()
        assert svc.WEATHER_CODES == {}
        assert svc.get_weather_code("1") == "Unknown code"


# ==========================================
# 2. Geocoding (`get_location_coordinates`)
# ==========================================

def test_get_location_coordinates_empty_input(service):
    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("   ")
    assert exc.value.status_code == 400
    assert exc.value.detail == "Location parameter cannot be empty."


@patch("services.weather_service._session.get")
def test_get_location_coordinates_success_and_lru_cache(mock_get, service):
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "results": [{"latitude": 53.2587, "longitude": -2.5181}]
    }
    mock_get.return_value = mock_resp

    # First call hits external API
    coords1 = service.get_location_coordinates("  Northwich  ")
    assert coords1 == (53.2587, -2.5181)
    assert mock_get.call_count == 1

    # Second call with same stripped string returns cached tuple
    coords2 = service.get_location_coordinates("Northwich")
    assert coords2 == (53.2587, -2.5181)
    assert mock_get.call_count == 1


@patch("services.weather_service._session.get")
def test_get_location_coordinates_not_found(mock_get, service):
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"results": []}
    mock_get.return_value = mock_resp

    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("Atlantis")
    assert exc.value.status_code == 404
    assert "No coordinates found" in exc.value.detail


@patch("services.weather_service._session.get")
def test_get_location_coordinates_timeout(mock_get, service):
    mock_get.side_effect = requests.Timeout("Timed out")

    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("London")
    assert exc.value.status_code == 504


@patch("services.weather_service._session.get")
def test_get_location_coordinates_http_error(mock_get, service):
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_get.side_effect = requests.HTTPError("Service Unavailable", response=mock_resp)

    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("London")
    assert exc.value.status_code == 502
    assert "503" in exc.value.detail


@patch("services.weather_service._session.get")
def test_get_location_coordinates_network_error(mock_get, service):
    mock_get.side_effect = requests.ConnectionError("DNS resolution failed")

    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("London")
    assert exc.value.status_code == 502
    assert "Network error" in exc.value.detail


@patch("services.weather_service._session.get")
@pytest.mark.parametrize(
    "bad_payload",
    [
        {"results": [{"latitude": 51.5}]},  # Missing longitude (KeyError)
        {"results": [{"latitude": "not-a-float", "longitude": -0.1}]},  # ValueError
        {"results": [None]},  # TypeError
    ],
)
def test_get_location_coordinates_malformed_payload(mock_get, service, bad_payload):
    mock_resp = MagicMock()
    mock_resp.json.return_value = bad_payload
    mock_get.return_value = mock_resp

    with pytest.raises(HTTPException) as exc:
        service.get_location_coordinates("London")
    assert exc.value.status_code == 502
    assert "Unexpected geocoding payload structure" in exc.value.detail


# ==========================================
# 3. Met Office API (`call_met_office`)
# ==========================================

def test_call_met_office_missing_api_key(service):
    with pytest.raises(HTTPException) as exc:
        service.call_met_office("https://example.com", api_key="")
    assert exc.value.status_code == 500
    assert exc.value.detail == "Weather service is not configured."

@patch("services.weather_service._session.get")
def test_call_met_office_timeout(mock_get, service, caplog):
    mock_get.side_effect = requests.Timeout("Connection timed out")

    with pytest.raises(HTTPException) as exc:
        service.call_met_office("https://example.com", api_key="valid-key")

    assert exc.value.status_code == 504
    assert exc.value.detail == "Weather service request timed out."
    assert "Met Office API request timed out for URL: https://example.com" in caplog.text

@patch("services.weather_service._session.get")
def test_call_met_office_success(mock_get, service):
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"features": []}
    mock_get.return_value = mock_resp

    result = service.call_met_office(
        api_url="https://example.com",
        api_key="secret-key",
        query_params={"lat": 51.5, "lon": -0.12},
    )

    assert result == {"features": []}
    mock_get.assert_called_once_with(
        "https://example.com",
        headers={"accept": "application/json", "apikey": "secret-key"},
        params={"lat": 51.5, "lon": -0.12},
        timeout=5.0,
    )


@patch("services.weather_service._session.get")
def test_call_met_office_http_error(mock_get, service):
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_get.side_effect = requests.HTTPError("Unauthorized", response=mock_resp)

    with pytest.raises(HTTPException) as exc:
        service.call_met_office("https://example.com", api_key="invalid-key")
    assert exc.value.status_code == 502
    assert exc.value.detail == "Upstream weather service returned an error."


@patch("services.weather_service._session.get")
def test_call_met_office_request_exception(mock_get, service):
    mock_get.side_effect = requests.RequestException("Connection reset")

    with pytest.raises(HTTPException) as exc:
        service.call_met_office("https://example.com", api_key="valid-key")
    assert exc.value.status_code == 502
    assert exc.value.detail == "Unable to reach upstream weather service."


# ==========================================
# 4. Metric Formatting (`_format_metric`)
# ==========================================

@pytest.mark.parametrize(
    "value,unit,expected",
    [
        (18.5, "°C", "18.5°C"),
        (0, "%", "0%"),
        (1013, "", "1013"),
        (None, "°C", "N/A"),
    ],
)
def test_format_metric(value, unit, expected):
    assert WeatherService._format_metric(value, unit) == expected

# ==========================================
# 1. Input & Geocoding Validation
# ==========================================

@pytest.mark.parametrize("invalid_location", ["", "   ", None])
def test_get_observation_empty_or_whitespace_location(service, invalid_location):
    with pytest.raises(HTTPException) as exc:
        service.get_observation(invalid_location)
    assert exc.value.status_code == 400
    assert exc.value.detail == "Location must be provided."


def test_get_observation_geocoding_exception_raises_502(service):
    with patch.object(
        service, "get_location_coordinates", side_effect=RuntimeError("API down")
    ):
        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich")
        assert exc.value.status_code == 502
        assert exc.value.detail == "Unable to resolve location coordinates."


@pytest.mark.parametrize("bad_coords", [None, (), (53.25,), (53.25, -2.51, 100)])
def test_get_observation_invalid_coords_length_raises_404(service, bad_coords):
    with patch.object(service, "get_location_coordinates", return_value=bad_coords):
        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich")
        assert exc.value.status_code == 404
        assert "Could not find coordinates" in exc.value.detail


# ==========================================
# 2. Nearest Observation Site Lookup
# ==========================================

@pytest.mark.parametrize("bad_sites_response", [[], {}, "invalid", None])
def test_get_observation_no_nearest_sites_raises_404(service, bad_sites_response):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=bad_sites_response):
        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich")
        assert exc.value.status_code == 404
        assert exc.value.detail == "No weather observation stations found near that location."


@pytest.mark.parametrize(
    "invalid_site_entry",
    [
        [{"area": "Rostherne"}],  # Missing 'geohash' key
        [{"geohash": "", "area": "Rostherne"}],  # Empty 'geohash'
        [{"geohash": None, "area": "Rostherne"}],  # None 'geohash'
        ["not-a-dict"],  # Non-dict item in list
    ],
)
def test_get_observation_missing_geohash_raises_502(service, invalid_site_entry):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=invalid_site_entry):
        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich")
        assert exc.value.status_code == 502
        assert exc.value.detail == "Invalid station data received from weather service."


# ==========================================
# 4. Successful Forecast & Summary Formatting
# ==========================================

def test_get_observation_specific_date_hour_success(
    weather_service, mock_nearest_sites, mock_observations
):
    weather_service.call_met_office = MagicMock(
        side_effect=[mock_nearest_sites, mock_observations]
    )

    result = weather_service.get_observation(
        location="  Northwich  ",
        target_date="02-12-2026",
        target_hour=12,
    )

    assert result == {
        "location": "  Northwich  ",
        "met_location": "Northwich",
        "date": "2026-12-02T12:00:00Z",
        "summary": (
            "Sunny day, Temperature: 9.2°C, Wind: Speed 14mph, "
            "Direction W, Gust 22mph, Humidity: 75%, Visibility: 12000m"
        ),
        "timeSeries": [mock_observations[1]],
    }

    # Verify dependency calls
    weather_service.get_location_coordinates.assert_called_once_with("Northwich")
    weather_service.get_weather_code.assert_called_once_with("3")
    assert weather_service.call_met_office.call_count == 2
    weather_service.call_met_office.assert_any_call(
        f"{MET_OFFICE_URL}/observation-land/1/nearest",
        MET_OFFICE_OBS_API_KEY,
        {"lat": 53.26, "lon": -2.52},
    )
    weather_service.call_met_office.assert_any_call(
        f"{MET_OFFICE_URL}/observation-land/1/gcw2j",
        MET_OFFICE_OBS_API_KEY,
    )


def test_get_observation_defaults_to_current_utc_success(
    weather_service, mock_nearest_sites, mock_observations
):
    weather_service.call_met_office = MagicMock(
        side_effect=[mock_nearest_sites, mock_observations]
    )
    fixed_now = datetime(2026, 12, 2, 11, 45, 0, tzinfo=timezone.utc)

    # Patch `datetime` inside the module where `get_observation` lives
    with patch("services.weather_service.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        mock_datetime.strptime.side_effect = datetime.strptime

        result = weather_service.get_observation(location="Northwich")

    assert result["date"] == "2026-12-02T11:00:00Z"
    assert result["met_location"] == "Northwich"
    assert result["timeSeries"] == [mock_observations[0]]
    weather_service.get_weather_code.assert_called_once_with("1")


def test_get_observation_missing_weather_code_and_metrics_success(
    weather_service, mock_nearest_sites
):
    sparse_observations = [
        {
            "datetime": "2026-12-02T09:00:00Z",
            "weather_code": None,
            "temperature": None,
            "wind_speed": 5,
            "wind_direction": None,
            "wind_gust": None,
            "humidity": None,
            "visibility": None,
        }
    ]
    weather_service.call_met_office = MagicMock(
        side_effect=[mock_nearest_sites, sparse_observations]
    )

    result = weather_service.get_observation(
        location="Northwich",
        target_date="02-12-2026",
        target_hour=9,
    )

    assert result["summary"] == (
        "Unknown, Temperature: N/A, Wind: Speed 5mph, "
        "Direction N/A, Gust N/A, Humidity: N/A, Visibility: N/A"
    )
    weather_service.get_weather_code.assert_not_called()


def test_get_observation_success_missing_sensor_metrics(service):
    """Ensure missing weather_code becomes 'Unknown' and None metrics become 'N/A'."""
    nearest_sites = [{"geohash": "gcw2", "area": "Rostherne No 2"}]
    current_date = datetime.now(timezone.utc).replace(minute=0, second=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    partial_obs = {
        "datetime": current_date,
        "temperature": 8.0,
        # weather_code, wind_speed, wind_direction, wind_gust, humidity, visibility omitted
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", side_effect=[nearest_sites, [partial_obs]]):

        result = service.get_observation("Northwich")

    assert result["summary"] == (
        "Unknown, "
        "Temperature: 8.0°C, "
        "Wind: Speed N/A, "
        "Direction N/A, "
        "Gust N/A, "
        "Humidity: N/A, "
        "Visibility: N/A"
    )
    assert result["timeSeries"] == [partial_obs]
    
# ==========================================
# 1. Payload Validation & Error Handling
# ==========================================

@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"features": []},
        {"features": None},
        {"features": "not-a-list"},
    ],
)
def test_get_hourly_forecast_missing_or_empty_features_raises_404(service, bad_payload):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=bad_payload):
        with pytest.raises(HTTPException) as exc:
            service.get_hourly_forecast("Northwich", "30-11-2026", 14)
        assert exc.value.status_code == 404
        assert "No forecast features returned" in exc.value.detail


@pytest.mark.parametrize(
    "bad_feature",
    [
        {"features": [{}]},
        {"features": [{"properties": None}]},
        {"features": [{"properties": ["not-a-dict"]}]},
    ],
)
def test_get_hourly_forecast_invalid_properties_raises_502(service, bad_feature):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=bad_feature):
        with pytest.raises(HTTPException) as exc:
            service.get_hourly_forecast("Northwich", "30-11-2026", 14)
        assert exc.value.status_code == 502
        assert "Missing or invalid 'properties' object" in exc.value.detail


def test_get_hourly_forecast_no_matching_date_or_hour_raises_404(service):
    payload = {
        "features": [
            {
                "properties": {
                    "location": {"name": "Northwich"},
                    "timeSeries": [
                        {"time": "2026-11-30T12:00Z"},  # Wrong hour
                        {"time": "2026-12-01T14:00Z"},  # Wrong date
                    ],
                }
            }
        ]
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload):
        with pytest.raises(HTTPException) as exc:
            service.get_hourly_forecast("Northwich", "30-11-2026", 14)
        assert exc.value.status_code == 404
        assert exc.value.detail == "No forecast found matching 30-11-2026 at 14."


# ==========================================
# 2. Timestamp Parsing & Matching Logic
# ==========================================

def test_get_hourly_forecast_skips_malformed_timestamps_and_finds_match(service):
    matching_entry = {
        "time": "2026-11-30T14:00Z",
        "significantWeatherCode": 1,
        "screenTemperature": 10.5,
        "probOfPrecipitation": 10,
        "windSpeed10m": 8,
        "windDirectionFrom10m": 180,
        "windGustSpeed10m": 15,
        "screenRelativeHumidity": 75,
        "visibility": 20000,
    }
    payload = {
        "features": [
            {
                "properties": {
                    "location": {"name": "Northwich"},
                    "timeSeries": [
                        {},  # Missing 'time' (KeyError)
                        {"time": None},  # None 'time' (TypeError)
                        {"time": "invalid-date-format"},  # Bad format (ValueError)
                        {"time": "2026-11-30T13:00Z"},  # Non-matching hour
                        matching_entry,  # Valid match
                    ],
                }
            }
        ]
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload), \
         patch.object(service, "degrees_to_compass", return_value="S"):

        result = service.get_hourly_forecast("Northwich", "30-11-2026", 14)

    assert result["date"] == "2026-11-30T14:00Z"
    assert result["timeSeries"] == [matching_entry]


# ==========================================
# 3. Successful Forecast & Formatting
# ==========================================

def test_get_hourly_forecast_success_full_metrics(service):
    matching_entry = {
        "time": "2026-11-30T09:00Z",
        "significantWeatherCode": 7,
        "screenTemperature": 9.2,
        "probOfPrecipitation": 80,
        "windSpeed10m": 16,
        "windDirectionFrom10m": 225,
        "windGustSpeed10m": 28,
        "screenRelativeHumidity": 91,
        "visibility": 8000,
    }
    payload = {
        "features": [
            {
                "properties": {
                    "location": {"name": "Northwich Station"},
                    "timeSeries": [matching_entry],
                }
            }
        ]
    }

    with patch("services.weather_service.MET_OFFICE_API_KEY", "hourly-test-key"), \
         patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload) as mock_call, \
         patch.object(service, "degrees_to_compass", return_value="SW") as mock_compass:

        result = service.get_hourly_forecast("Northwich", "30-11-2026", 9)

    mock_call.assert_called_once_with(
        f"{MET_OFFICE_URL}/sitespecific/v0/point/hourly",
        "hourly-test-key",
        {
            "excludeParameterMetadata": "TRUE",
            "includeLocationName": "TRUE",
            "latitude": 53.2587,
            "longitude": -2.5181,
        },
    )
    mock_compass.assert_called_once_with(225.0)

    assert result == {
        "location": "Northwich",
        "met_location": "Northwich Station",
        "date": "2026-11-30T09:00Z",
        "summary": (
            "Cloudy, "
            "Temperature: 9.2°C, "
            "Precipitation: 80%, "
            "Wind: Speed 16mph, "
            "Direction SW, "
            "Gust 28mph, "
            "Humidity: 91%, "
            "Visibility: 8000m"
        ),
        "timeSeries": [matching_entry],
    }


def test_get_hourly_forecast_missing_station_and_metrics(service):
    """Ensure missing location name defaults to 'Unknown station' and missing metrics become 'N/A'."""
    partial_entry = {
        "time": "2026-11-30T15:00Z",
        # All weather metrics omitted
    }
    payload = {
        "features": [
            {
                "properties": {
                    "location": None,  # Tests `(forecast.get("location") or {}).get(...)`
                    "timeSeries": [partial_entry],
                }
            }
        ]
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload), \
         patch.object(service, "degrees_to_compass") as mock_compass:

        result = service.get_hourly_forecast("Northwich", "30-11-2026", 15)

    mock_compass.assert_not_called()
    assert result["met_location"] == "Unknown station"
    assert result["summary"] == (
        "Unknown, "
        "Temperature: N/A, "
        "Precipitation: N/A, "
        "Wind: Speed N/A, "
        "Direction N/A, "
        "Gust N/A, "
        "Humidity: N/A, "
        "Visibility: N/A"
    )

# ==========================================
# 1. `degrees_to_compass` Tests
# ==========================================

def test_degrees_to_compass_none():
    assert WeatherService.degrees_to_compass(None) is None


@pytest.mark.parametrize(
    "degrees,expected",
    [
        (0, "N"),
        (360, "N"),
        (359.9, "N"),
        (22.5, "NNE"),
        (45, "NE"),
        (67.5, "ENE"),
        (90, "E"),
        (112.5, "ESE"),
        (135, "SE"),
        (157.5, "SSE"),
        (180, "S"),
        (202.5, "SSW"),
        (225, "SW"),
        (247.5, "WSW"),
        (270, "W"),
        (292.5, "WNW"),
        (315, "NW"),
        (337.5, "NNW"),
        (-90, "W"),    # Negative angle normalization
        (450, "E"),    # > 360 normalization
    ],
)
def test_degrees_to_compass_cardinal_and_boundaries(degrees, expected):
    assert WeatherService.degrees_to_compass(degrees) == expected


# ==========================================
# 2. `get_daily_forecast` Error & Edge Cases
# ==========================================

@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"features": []},
        {"features": None},
        {"features": "not-a-list"},
    ],
)
def test_get_daily_forecast_missing_or_empty_features_raises_404(service, bad_payload):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=bad_payload):
        with pytest.raises(HTTPException) as exc:
            service.get_daily_forecast("Northwich", "30-11-2026")
        assert exc.value.status_code == 404
        assert "No forecast features returned" in exc.value.detail


@pytest.mark.parametrize(
    "bad_feature",
    [
        {"features": [{}]},
        {"features": [{"properties": None}]},
        {"features": [{"properties": ["not-a-dict"]}]},
    ],
)
def test_get_daily_forecast_invalid_properties_raises_502(service, bad_feature):
    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=bad_feature):
        with pytest.raises(HTTPException) as exc:
            service.get_daily_forecast("Northwich", "30-11-2026")
        assert exc.value.status_code == 502
        assert "Missing or invalid 'properties' object" in exc.value.detail


def test_get_daily_forecast_skips_bad_timestamps_and_raises_404_when_unmatched(service):
    payload = {
        "features": [
            {
                "properties": {
                    "location": {"name": "Northwich"},
                    "timeSeries": [
                        {},  # KeyError
                        {"time": None},  # TypeError
                        {"time": "invalid-timestamp"},  # ValueError
                        {"time": "2026-12-01T00:00Z"},  # Different date
                    ],
                }
            }
        ]
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload):
        with pytest.raises(HTTPException) as exc:
            service.get_daily_forecast("Northwich", "30-11-2026")
        assert exc.value.status_code == 404
        assert exc.value.detail == "No forecast found matching 30-11-2026."


# ==========================================
# 3. `get_daily_forecast` Success Cases
# ==========================================

def test_get_daily_forecast_success_full_metrics(service):
    matching_day = {
        "time": "2026-11-30T00:00Z",
        "daySignificantWeatherCode": 1,
        "dayMaxScreenTemperature": 14.5,
        "dayMaxFeelsLikeTemp": 13.0,
        "dayProbabilityOfPrecipitation": 15,
        "midday10MWindSpeed": 12,
        "midday10MWindDirection": 180,
        "midday10MWindGust": 20,
        "middayRelativeHumidity": 68,
        "middayVisibility": 25000,
        "nightSignificantWeatherCode": 0,
        "nightMinScreenTemperature": 4.2,
        "nightMinFeelsLikeTemp": 2.1,
        "nightProbabilityOfPrecipitation": 5,
        "midnight10MWindSpeed": 7,
        "midnight10MWindDirection": 270,
        "midnight10MWindGust": 13,
        "midnightRelativeHumidity": 85,
        "midnightVisibility": 18000,
    }
    payload = {
        "features": [
            {
                "properties": {
                    "location": {"name": "Northwich Station"},
                    "timeSeries": [
                        {"time": "2026-11-29T00:00Z"},
                        matching_day,
                    ],
                }
            }
        ]
    }

    with patch("services.weather_service.MET_OFFICE_API_KEY", "daily-test-key"), \
         patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload) as mock_call:

        result = service.get_daily_forecast("Northwich", "30-11-2026")

    mock_call.assert_called_once_with(
        f"{MET_OFFICE_URL}/sitespecific/v0/point/daily",
        "daily-test-key",
        {
            "excludeParameterMetadata": "TRUE",
            "includeLocationName": "TRUE",
            "latitude": 53.2587,
            "longitude": -2.5181,
        },
    )

    assert result == {
        "location": "Northwich",
        "met_location": "Northwich Station",
        "date": "2026-11-30T00:00Z",
        "summary": [
            {
                "day": (
                    "Sunny day, "
                    "Temperature: 14.5°C, "
                    "Feels Like: 13.0°C, "
                    "Precipitation: 15%, "
                    "Wind: Speed 12mph, "
                    "Direction S, "
                    "Gust 20mph, "
                    "Humidity: 68%, "
                    "Visibility: 25000m"
                )
            },
            {
                "night": (
                    "Clear night, "
                    "Temperature: 4.2°C, "
                    "Feels Like: 2.1°C, "
                    "Precipitation: 5%, "
                    "Wind: Speed 7mph, "
                    "Direction W, "
                    "Gust 13mph, "
                    "Humidity: 85%, "
                    "Visibility: 18000m"
                )
            },
        ],
        "timeSeries": [matching_day],
    }


def test_get_daily_forecast_missing_station_and_metrics(service):
    """Ensure missing location defaults to 'Unknown station' and omitted metrics become 'N/A'."""
    partial_day = {
        "time": "2026-11-30T00:00Z",
        # All day and night metrics omitted
    }
    payload = {
        "features": [
            {
                "properties": {
                    "location": None,
                    "timeSeries": [partial_day],
                }
            }
        ]
    }

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", return_value=payload):

        result = service.get_daily_forecast("Northwich", "30-11-2026")

    assert result["met_location"] == "Unknown station"
    assert result["summary"] == [
        {
            "day": (
                "Unknown, "
                "Temperature: N/A, "
                "Feels Like: N/A, "
                "Precipitation: N/A, "
                "Wind: Speed N/A, "
                "Direction N/A, "
                "Gust N/A, "
                "Humidity: N/A, "
                "Visibility: N/A"
            )
        },
        {
            "night": (
                "Unknown, "
                "Temperature: N/A, "
                "Feels Like: N/A, "
                "Precipitation: N/A, "
                "Wind: Speed N/A, "
                "Direction N/A, "
                "Gust N/A, "
                "Humidity: N/A, "
                "Visibility: N/A"
            )
        },
    ]
    assert result["timeSeries"] == [partial_day]
    
def test_get_observation_specific_time_success(service):
    nearest_sites = [{"geohash": "gcw2", "area": "Rostherne No 2"}]
    observations = [
        {"datetime": "2026-11-29T13:00:00Z", "temperature": 13.07, "weather_code": 1},
        {
            "datetime": "2026-11-29T14:00:00Z",
            "temperature": 12.31,
            "weather_code": 7,
            "wind_speed": 5.6,
            "wind_direction": "SW",
            "wind_gust": 8.9,
            "humidity": 76,
            "visibility": 25190,
        },
        {"datetime": "2026-11-29T15:00:00Z", "temperature": 12.03, "weather_code": 1},
    ]

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", side_effect=[nearest_sites, observations]):

        result = service.get_observation("Northwich", target_date="29-11-2026", target_hour=14)

    assert result["date"] == "2026-11-29T14:00:00Z"
    assert result["timeSeries"] == [observations[1]]
    assert result["summary"] == (
        "Cloudy, "
        "Temperature: 12.31°C, "
        "Wind: Speed 5.6mph, "
        "Direction SW, "
        "Gust 8.9mph, "
        "Humidity: 76%, "
        "Visibility: 25190m"
    )


def test_get_observation_specific_time_not_found_raises_404(service):
    nearest_sites = [{"geohash": "gcw2", "area": "Rostherne No 2"}]
    observations = [{"datetime": "2026-11-29T14:00:00Z", "temperature": 12.31}]

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", side_effect=[nearest_sites, observations]):

        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich", target_date="29-11-2026", target_hour=18)

    assert exc.value.status_code == 404
    assert exc.value.detail == "No observation found matching 29-11-2026 at 18:00."


@pytest.mark.parametrize(
    "target_date,target_hour",
    [
        ("29-11-2026", None),
        (None, 14),
    ],
)
def test_get_observation_partial_time_params_raises_400(service, target_date, target_hour):
    with pytest.raises(HTTPException) as exc:
        service.get_observation("Northwich", target_date=target_date, target_hour=target_hour)

    assert exc.value.status_code == 400
    assert "Both target_date and target_hour" in exc.value.detail


def test_get_observation_invalid_date_format_raises_400(service):
    nearest_sites = [{"geohash": "gcw2", "area": "Rostherne No 2"}]
    observations = [{"datetime": "2026-11-29T14:00:00Z"}]

    with patch.object(service, "get_location_coordinates", return_value=(53.2587, -2.5181)), \
         patch.object(service, "call_met_office", side_effect=[nearest_sites, observations]):

        with pytest.raises(HTTPException) as exc:
            service.get_observation("Northwich", target_date="2026/11/29", target_hour=14)

    assert exc.value.status_code == 400
    assert exc.value.detail == "Invalid target_date or target_hour format."