from unittest.mock import MagicMock
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Adjust the import path below to match your project structure
from routers.weather import router, get_weather_service
from services.weather_service import WeatherService

# 1. Set up a test FastAPI app and mount the router
app = FastAPI()
app.include_router(router)


@pytest.fixture
def mock_weather_service():
    """Provides a mocked WeatherService instance."""
    return MagicMock(spec=WeatherService)


@pytest.fixture
def client(mock_weather_service):
    """Provides a TestClient with the WeatherService dependency overridden."""
    app.dependency_overrides[get_weather_service] = lambda: mock_weather_service
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ==========================================
# Tests for GET /v1/weather/hourly
# ==========================================


def test_get_hourly_forecast_success(client, mock_weather_service):
    expected_response = {"location": "Northwich", "temp": 12.5, "hour": 14}
    mock_weather_service.get_hourly_forecast.return_value = expected_response

    response = client.get(
        "/v1/weather/hourly",
        params={"location": "Northwich", "date": "2026-12-01", "hour": 14},
    )

    assert response.status_code == 200
    assert response.json() == expected_response
    mock_weather_service.get_hourly_forecast.assert_called_once_with(
        "Northwich", "2026-12-01", 14
    )


def test_get_hourly_forecast_missing_params(client, mock_weather_service):
    # Omitting required 'hour' and 'date' parameters
    response = client.get("/v1/weather/hourly", params={"location": "Northwich"})

    assert response.status_code == 422
    mock_weather_service.get_hourly_forecast.assert_not_called()


def test_get_hourly_forecast_invalid_hour_type(client, mock_weather_service):
    response = client.get(
        "/v1/weather/hourly",
        params={"location": "Northwich", "date": "2026-12-01", "hour": "not-an-int"},
    )

    assert response.status_code == 422
    mock_weather_service.get_hourly_forecast.assert_not_called()


# ==========================================
# Tests for GET /v1/weather/daily
# ==========================================


def test_get_daily_forecast_success(client, mock_weather_service):
    expected_response = {"location": "Northwich", "high": 14.0, "low": 6.0}
    mock_weather_service.get_daily_forecast.return_value = expected_response

    response = client.get(
        "/v1/weather/daily",
        params={"location": "Northwich", "date": "2026-12-01"},
    )

    assert response.status_code == 200
    assert response.json() == expected_response
    mock_weather_service.get_daily_forecast.assert_called_once_with(
        "Northwich", "2026-12-01"
    )


def test_get_daily_forecast_missing_date(client, mock_weather_service):
    response = client.get("/v1/weather/daily", params={"location": "Northwich"})

    assert response.status_code == 422
    mock_weather_service.get_daily_forecast.assert_not_called()


# ==========================================
# Tests for GET /v1/weather/observations
# ==========================================


def test_get_observation_all_params_success(client, mock_weather_service):
    expected_response = {"location": "Northwich", "observed_temp": 11.2}
    mock_weather_service.get_observation.return_value = expected_response

    response = client.get(
        "/v1/weather/observations",
        params={
            "location": "Northwich",
            "target_date": "29-11-2026",
            "target_hour": 14,
        },
    )

    assert response.status_code == 200
    assert response.json() == expected_response
    mock_weather_service.get_observation.assert_called_once_with(
        location="Northwich", target_date="29-11-2026", target_hour=14
    )


def test_get_observation_only_required_params(client, mock_weather_service):
    expected_response = {"location": "Northwich", "observed_temp": 10.0}
    mock_weather_service.get_observation.return_value = expected_response

    response = client.get(
        "/v1/weather/observations", params={"location": "Northwich"}
    )

    assert response.status_code == 200
    assert response.json() == expected_response
    mock_weather_service.get_observation.assert_called_once_with(
        location="Northwich", target_date=None, target_hour=None
    )


@pytest.mark.parametrize("invalid_date", ["2026-11-29", "29/11/2026", "invalid-date"])
def test_get_observation_invalid_date_pattern(
    client, mock_weather_service, invalid_date
):
    response = client.get(
        "/v1/weather/observations",
        params={"location": "Northwich", "target_date": invalid_date},
    )

    assert response.status_code == 422
    mock_weather_service.get_observation.assert_not_called()


@pytest.mark.parametrize("invalid_hour", [-1, 24, 100])
def test_get_observation_hour_out_of_bounds(
    client, mock_weather_service, invalid_hour
):
    response = client.get(
        "/v1/weather/observations",
        params={"location": "Northwich", "target_hour": invalid_hour},
    )

    assert response.status_code == 422
    mock_weather_service.get_observation.assert_not_called()
    
def test_get_weather_service_returns_instance():
    service = get_weather_service()
    
    assert isinstance(service, WeatherService)