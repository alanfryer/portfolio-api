from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import os
from typing import Any, Dict, Tuple, Optional
from fastapi import HTTPException, status
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

MET_OFFICE_URL = "https://data.hub.api.metoffice.gov.uk"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_CODES_FILE = "weather_codes.json"
MET_OFFICE_API_KEY = os.getenv("MET_OFFICE_API_KEY", "").strip()
MET_OFFICE_OBS_API_KEY = os.getenv("MET_OFFICE_OBS_API_KEY", "").strip()

PRESSURE_TENDENCIES = {
    "S": "Steady",
    "R": "Rising",
    "F": "Falling"
}
# Setup standard structured logging instead of using print()
logger = logging.getLogger("portfolio_app")


# Reuse a single HTTP session with retries for connection pooling and resilience
_session = requests.Session()
_retries = Retry(total=3, backoff_factor=0.3, status_forcelist=[429, 500, 502, 503, 504])
_session.mount("https://", HTTPAdapter(max_retries=_retries))

@lru_cache(maxsize=256)
def _fetch_open_meteo_coords(cleaned_location: str) -> Optional[Tuple[float, float]]:
    """Cached standalone helper to avoid memory leaks on `self`."""
    params = {
        "name": cleaned_location,
        "count": 1,
        "language": "en",
        "format": "json",
    }
    response = _session.get(GEOCODE_URL, params=params, timeout=5.0)
    response.raise_for_status()
    data = response.json()

    results = data.get("results")
    if not results:
        return None

    top_match = results[0]
    return float(top_match["latitude"]), float(top_match["longitude"])
class WeatherService:

    WEATHER_CODES: Dict[str, str] = None
    def __init__(self):
        if WeatherService.WEATHER_CODES is None:
            WeatherService.WEATHER_CODES = self._load_weather_codes()

        logger.info("Initialized the Weather Service")
    
    @staticmethod    
    def _load_weather_codes():
        """Load weather code descriptions once at module import."""
        try:
            logger.info(f"Loading weather codes from file {WEATHER_CODES_FILE}")
            with open(WEATHER_CODES_FILE, "r", encoding="utf-8") as file:
                return json.load(file)

        except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
            logger.error("Could not load weather codes from '%s': %s", WEATHER_CODES_FILE, e)
            return {}

    def get_weather_code(self, code: str) -> str:
        """Return human-readable weather description for a Met Office weather code."""
        return self.WEATHER_CODES.get(str(code), "Unknown code")
    
    def get_location_coordinates(self, location: str) -> Tuple[float, float]:
        cleaned = location.strip()
        if not cleaned:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Location parameter cannot be empty.",
            )

        try:
            coords = _fetch_open_meteo_coords(cleaned)
        except requests.Timeout as e:
            msg = f"Geocoding request timed out for '{cleaned}'"
            logger.warning(msg)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=msg,
            ) from e
        except requests.HTTPError as e:
            status_code = (
                e.response.status_code if e.response is not None else "Unknown"
            )
            msg = f"Geocoding API HTTP error ({status_code}) for '{cleaned}': {e}"
            logger.warning(msg)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=msg,
            ) from e
        except requests.RequestException as e:
            msg = f"Network error geocoding '{cleaned}': {e}"
            logger.warning(msg)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=msg,
            ) from e
        except (ValueError, KeyError, TypeError) as e:
            msg = f"Unexpected geocoding payload structure for '{cleaned}': {e}"
            logger.error(msg)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=msg,
            ) from e

        # Business logic sits cleanly outside the try/except block
        if coords is None:
            msg = f"No coordinates found for location '{cleaned}'."
            logger.info(msg)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
        return coords   


    def call_met_office(self,
        api_url: str,
        api_key: str,
        query_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Retrieve data from the Met Office DataHub API."""
        if not api_key:
            logger.error("Met Office API key is missing or empty.")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Weather service is not configured.",
            )

        headers = {
            "accept": "application/json",
            "apikey": api_key,
        }

        try:
            response = _session.get(api_url, headers=headers, params=query_params, timeout=5.0)
            response.raise_for_status()
            return response.json()

        except requests.Timeout as e:
            logger.warning("Met Office API request timed out for URL: %s", api_url)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Weather service request timed out.",
            ) from e

        except requests.HTTPError as e:
            upstream_status = e.response.status_code if e.response is not None else "unknown"
            logger.warning(
                "Met Office API returned HTTP %s: %s", upstream_status, e
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Upstream weather service returned an error.",
            ) from e

        except requests.RequestException as e:
            logger.warning("Network or parsing error calling Met Office API: %s", e)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to reach upstream weather service.",
            ) from e

    @staticmethod
    def _format_metric(value: Any, unit: str = "") -> str:
        """Format an observation metric cleanly when sensor readings are missing."""
        return f"{value}{unit}" if value is not None else "N/A"
    
    @staticmethod
    def get_pressure_tendency(value: str) -> str | None:
        
        if not value:
            return None

        return PRESSURE_TENDENCIES.get(value.upper())
        
    def get_observation(
        self,
        location: str,
        target_date: Optional[str] = None,
        target_hour: Optional[int] = None,
    ) -> Dict:
        """Retrieve and format Met Office observations for a location (latest or specific date/hour)."""
        
        if target_hour is None:
            target_hour = datetime.now(timezone.utc).hour    
            
        if target_date is None:
            # If the date and time parameters are not set then set to the current date and hour
            target_date = datetime.now(timezone.utc).strftime("%d-%m-%Y")
        
        if not location or not location.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Location must be provided.",
            )

        try:
            coords = self.get_location_coordinates(location.strip())
        except HTTPException:
            raise
        except Exception as e:
            logger.warning("Failed to geocode location '%s': %s", location, e)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to resolve location coordinates.",
            ) from e

        if not coords or len(coords) != 2:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Could not find coordinates for location: {location}",
            )

        lat, lon = coords
        query_params = {"lat": round(lat, 2), "lon": round(lon, 2)}

        # 1. Find nearest observation site
        nearest_sites = self.call_met_office(
            f"{MET_OFFICE_URL}/observation-land/1/nearest",
            MET_OFFICE_OBS_API_KEY,
            query_params,
        )

        if not isinstance(nearest_sites, list) or not nearest_sites:
            logger.warning("No observation sites found near (%s, %s)", lat, lon)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No weather observation stations found near that location.",
            )

        geohash = nearest_sites[0].get("geohash") if isinstance(nearest_sites[0], dict) else None
        if not geohash:
            logger.error("Missing 'geohash' in Met Office nearest site response: %s", nearest_sites[0])
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Invalid station data received from weather service.",
            )

        station = nearest_sites[0].get("area")

        # 2. Fetch observations for that geohash
        observations = self.call_met_office(
            f"{MET_OFFICE_URL}/observation-land/1/{geohash}",
            MET_OFFICE_OBS_API_KEY,
        )

        if not isinstance(observations, list) or not observations:
            logger.warning("No observation records available for geohash '%s'", geohash)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No current weather observations available for this station.",
            )

            
        # 3. Select observation (specific timestamp via next() or latest)

        try:
            parsed_date = datetime.strptime(target_date, "%d-%m-%Y").strftime("%Y-%m-%d")
            target_iso = f"{parsed_date}T{int(target_hour):02d}:00:00Z"
        except (ValueError, TypeError) as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid target_date or target_hour format.",
            ) from e

        selected = next(
            (obs for obs in observations if isinstance(obs, dict) and obs.get("datetime") == target_iso),
            None,
        )
        
        if selected is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No observation found matching {target_date} at {target_hour}:00.",
            )

        weather_code = selected.get("weather_code")
        weather_description = (
            self.get_weather_code(str(weather_code)) if weather_code is not None else "Unknown"
        )
        weather_date = selected.get("datetime")
        
        summary = (
            f"{weather_description}, "
            f"Temperature: {self._format_metric(selected.get('temperature'), '°C')}, "
            f"Wind: Speed {self._format_metric(selected.get('wind_speed'), 'mph')}, "
            f"Direction {self._format_metric(selected.get('wind_direction'))}, "
            f"Gust {self._format_metric(selected.get('wind_gust'), 'mph')}, "
            f"Humidity: {self._format_metric(selected.get('humidity'), '%')}, "
            f"Visibility: {self._format_metric(selected.get('visibility'), 'm')}, "
            f"Pressure Tendency: {self.get_pressure_tendency(selected.get("pressure_tendency"))}"
        )

        logger.info("Weather Observation for '%s': %s %s", location, weather_date, summary)

        return {
            "location": location,
            "met_location": station,
            "date": weather_date,
            "summary": summary,
            "timeSeries": [selected],
        }

    def get_hourly_forecast(self, location: str, target_date: str, target_hour: int) -> Dict:
        """Parse a forecast dictionary and return the formatted weather string for a target date and hour."""

        if target_date is None:
            # If the date and time parameters are not set then set to the current date and hour
            target_date = datetime.now(timezone.utc).strftime("%d-%m-%Y")

        if target_hour is None:
            target_hour = datetime.now(timezone.utc).hour    
                    
        lat, lon = self.get_location_coordinates(location)

        query_params = {
            "excludeParameterMetadata": "TRUE",
            "includeLocationName": "TRUE",
            "latitude": lat,
            "longitude": lon,
        }     
        
        forecast = self.call_met_office(
            f"{MET_OFFICE_URL}/sitespecific/v0/point/hourly",
            MET_OFFICE_API_KEY,
            query_params
        )

        features = forecast.get("features")
        if not features or not isinstance(features, list):
            msg = f"No forecast features returned for '{location}'."
            logger.warning(msg)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)

        forecast = features[0].get("properties")

        if not isinstance(forecast, dict):
            msg = "Missing or invalid 'properties' object in forecast feature."
            logger.warning(msg)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=msg)
        
        station = (forecast.get("location") or {}).get("name", "Unknown station")
        days = forecast.get("timeSeries", [])

        for day in days:
            try:
                weather_date = day["time"]
                logger.info(weather_date)
                dt = datetime.strptime(weather_date, "%Y-%m-%dT%H:%MZ")
            except (KeyError, TypeError, ValueError) as e:
                logger.warning("Skipping entry due to invalid or missing timestamp: %s", e)
                continue

            if dt.strftime("%d-%m-%Y") != target_date or dt.hour != target_hour:
                continue

            raw_dir = day.get("windDirectionFrom10m")
            wind_direction = self.degrees_to_compass(float(raw_dir)) if raw_dir is not None else "N/A"

            weather_code = day.get("significantWeatherCode")
            weather_description = (
                self.get_weather_code(str(weather_code)) if weather_code is not None else "Unknown"
            )

            summary = (
                f"{weather_description}, "
                f"Temperature: {self._format_metric(day.get("screenTemperature"), '°C')}, "
                f"Precipitation: {self._format_metric(day.get("probOfPrecipitation"), '%')}, "
                f"Wind: Speed {self._format_metric(day.get("windSpeed10m"), 'mph')}, "
                f"Direction {self._format_metric(wind_direction,)}, "
                f"Gust {self._format_metric(day.get("windGustSpeed10m"), 'mph')}, "
                f"Humidity: {self._format_metric(day.get("screenRelativeHumidity"), '%')}, "
                f"Visibility: {self._format_metric(day.get("visibility"), 'm')}"
            )
            
            logger.info("Hourly Forecast for '%s': %s %s", location, weather_date, summary)
            
            return {
                "location": location,
                "met_location": station,
                "date": weather_date,
                "summary": summary,
                "timeSeries": [day]
            }
        
        msg = f"No forecast found matching {target_date} at {target_hour}."
        logger.warning(msg)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=msg,
        )

    def get_daily_forecast(self, location: str, target_date: str) -> Dict:
        """Parse a forecast dictionary and return the formatted weather string for a target date."""

        if target_date is None:
            # If the date and time parameters are not set then set to the current date and hour
            target_date = datetime.now(timezone.utc).strftime("%d-%m-%Y")
        
        lat, lon = self.get_location_coordinates(location)

        query_params = {
            "excludeParameterMetadata": "TRUE",
            "includeLocationName": "TRUE",
            "latitude": lat,
            "longitude": lon,
        }     
        
        forecast = self.call_met_office(
            f"{MET_OFFICE_URL}/sitespecific/v0/point/daily",
            MET_OFFICE_API_KEY,
            query_params
        )

        features = forecast.get("features")
        if not features or not isinstance(features, list):
            msg = f"No forecast features returned for '{location}'."
            logger.warning(msg)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)

        forecast = features[0].get("properties")

        if not isinstance(forecast, dict):
            msg = "Missing or invalid 'properties' object in forecast feature."
            logger.warning(msg)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=msg)
        
        station = (forecast.get("location") or {}).get("name", "Unknown station")
        days = forecast.get("timeSeries", [])

        for day in days:
            try:
                weather_date = day["time"]
                dt = datetime.strptime(weather_date, "%Y-%m-%dT%H:%MZ")
            except (KeyError, TypeError, ValueError) as e:
                logger.warning("Skipping entry due to invalid or missing timestamp: %s", e)
                continue

            if dt.strftime("%d-%m-%Y") != target_date:
                continue

            raw_dir = day.get("midday10MWindDirection")
            day_wind_direction = self.degrees_to_compass(float(raw_dir)) if raw_dir is not None else "N/A"            

            raw_dir = day.get("midnight10MWindDirection")
            night_wind_direction = self.degrees_to_compass(float(raw_dir)) if raw_dir is not None else "N/A" 

            weather_code = day.get("daySignificantWeatherCode")
            day_weather_description = (
                self.get_weather_code(str(weather_code)) if weather_code is not None else "Unknown"
            )
            
            weather_code = day.get("nightSignificantWeatherCode")
            night_weather_description = (
                self.get_weather_code(str(weather_code)) if weather_code is not None else "Unknown"
            )
            
            day_summary = (
                f"{day_weather_description}, "
                f"Temperature: {self._format_metric(day.get("dayMaxScreenTemperature"), '°C')}, "
                f"Feels Like: {self._format_metric(day.get("dayMaxFeelsLikeTemp"), '°C')}, "
                f"Precipitation: {self._format_metric(day.get("dayProbabilityOfPrecipitation"), '%')}, "
                f"Wind: Speed {self._format_metric(day.get("midday10MWindSpeed"), 'mph')}, "
                f"Direction {self._format_metric(day_wind_direction,)}, "
                f"Gust {self._format_metric(day.get("midday10MWindGust"), 'mph')}, "
                f"Humidity: {self._format_metric(day.get("middayRelativeHumidity"), '%')}, "
                f"Visibility: {self._format_metric(day.get("middayVisibility"), 'm')}"
            )
            
            night_summary = (
                f"{night_weather_description}, "
                f"Temperature: {self._format_metric(day.get("nightMinScreenTemperature"), '°C')}, "
                f"Feels Like: {self._format_metric(day.get("nightMinFeelsLikeTemp"), '°C')}, "
                f"Precipitation: {self._format_metric(day.get("nightProbabilityOfPrecipitation"), '%')}, "
                f"Wind: Speed {self._format_metric(day.get("midnight10MWindSpeed"), 'mph')}, "
                f"Direction {self._format_metric(night_wind_direction,)}, "
                f"Gust {self._format_metric(day.get("midnight10MWindGust"), 'mph')}, "
                f"Humidity: {self._format_metric(day.get("midnightRelativeHumidity"), '%')}, "
                f"Visibility: {self._format_metric(day.get("midnightVisibility"), 'm')}"
            )

            return {
                "location": location,
                "met_location": station,
                "date": weather_date,
                "summary": [{"day":day_summary},
                            {"night": night_summary}],
                "timeSeries": [day]
            }
        
        msg = f"No forecast found matching {target_date}."
        logger.warning(msg)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=msg,
        )
        
    @staticmethod
    def degrees_to_compass(degrees: float | int) -> str | None:
        if degrees is None:
            return None

        directions = [
            "N", "NNE", "NE", "ENE",
            "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW",
            "W", "WNW", "NW", "NNW"
        ]

        # Normalize degrees to [0, 360) and divide by 22.5
        index = round((degrees % 360) / 22.5) % 16
        return directions[index]