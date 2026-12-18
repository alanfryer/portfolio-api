import logging
from typing import Optional
from fastapi import APIRouter, Depends, Query
from services.weather_service import WeatherService

# Initialise the router module for weather operations
router = APIRouter(prefix="/v1/weather", tags=["Weather"])
logger = logging.getLogger("portfolio_app")

def get_weather_service() -> WeatherService:
    return WeatherService()


@router.get("/hourly")
def get_hourly_forecast(
    location: str = Query(..., description="City or town name, e.g. Northwich"),
    target_date: Optional[str] = Query(
        None,
        description="Optional date in DD-MM-YYYY format, e.g. 29-11-2026",
        pattern=r"^\d{2}-\d{2}-\d{4}$",
    ),
    target_hour: Optional[int] = Query(
        None,
        ge=0,
        le=23,
        description="Optional hour (0-23), e.g. 14",
    ),
    weather: WeatherService = Depends(get_weather_service)):
    """
    HTTP GET Endpoint: Fetches hourly forecast for a date and time.

    :param location: The location to return the weather for.
    :return: A JSON dictionary containing the weather, or a JSONResponse on failure.
    """
    
    return weather.get_hourly_forecast(location, target_date, target_hour)

@router.get("/daily")
def get_daily_forecast(
    location: str = Query(..., description="City or town name, e.g. Northwich"),
    target_date: Optional[str] = Query(
        None,
        description="Optional date in DD-MM-YYYY format, e.g. 29-11-2026",
        pattern=r"^\d{2}-\d{2}-\d{4}$",
    ),
    weather: WeatherService = Depends(get_weather_service)):
    """
    HTTP GET Endpoint: Fetches daily forecast for a date.

    :param location: The location to return the weather for.
    :return: A JSON dictionary containing the weather, or a JSONResponse on failure.
    """
    
    return weather.get_daily_forecast(location, target_date)

@router.get("/observations")
def get_observation(
    location: str = Query(..., description="City or town name, e.g. Northwich"),
    target_date: Optional[str] = Query(
        None,
        description="Optional date in DD-MM-YYYY format, e.g. 29-11-2026",
        pattern=r"^\d{2}-\d{2}-\d{4}$",
    ),
    target_hour: Optional[int] = Query(
        None,
        ge=0,
        le=23,
        description="Optional hour (0-23), e.g. 14",
    ),
    service: WeatherService = Depends(get_weather_service),
):
    return service.get_observation(
        location=location,
        target_date=target_date,
        target_hour=target_hour,
    )