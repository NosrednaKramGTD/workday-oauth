#!/usr/bin/env python3
"""
Workday OAuth + RaaS fetcher

Exchanges a Workday OAuth Refresh Token for a Bearer access token,
calls a RaaS report URL using the Bearer token, and parses JSON/CSV/XML
responses. Includes retries/backoff and structured error handling.

The RaaS URL is constructed from environment variables:
- WORKDAY_RAAS_OWNER: Report owner identifier
- WORKDAY_RAAS_REPORT_NAME: Report name identifier
- WORKDAY_RAAS_FORMAT: Report format (defaults to 'csv')

Additional query parameters can be passed via WORKDAY_RAAS_EXTRA_PARAMS
environment variable (JSON format, e.g., filters, date ranges, etc.).
All query parameters are preserved and passed through to the Workday API.

Author: Mark Anderson (NosrednaKram)
"""

import os
import sys
import json
import csv
import io
import logging
from typing import Optional, Tuple, Dict, Any
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from requests.exceptions import (
    RequestException,
    HTTPError,
    Timeout,
    ConnectionError,
)
from urllib3.util.retry import Retry
import dotenv
import pandas as pd


# -------------------------
# Domain: Exception Types
# -------------------------


class DomainError(Exception):
    """Base exception for domain-level errors."""

    pass


class ValidationError(DomainError):
    """Raised when input validation fails."""

    pass


class InfraError(Exception):
    """Base exception for infrastructure-level errors (network, I/O, etc.)."""

    pass


class TokenError(InfraError):
    """Raised when OAuth token operations fail."""

    pass


class RaaSError(InfraError):
    """Raised when RaaS API calls fail."""

    pass


# -------------------------
# Domain: Value Objects & Types
# -------------------------


class OAuthConfig:
    """OAuth configuration value object."""

    def __init__(
        self,
        base_url: str,
        tenant: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ):
        """
        Initialize OAuth configuration.

        Args:
            base_url: Workday base URL (e.g., wd2-impl-services1.myworkday.com)
            tenant: Workday tenant identifier
            client_id: OAuth client ID
            client_secret: OAuth client secret
            refresh_token: OAuth refresh token

        Raises:
            ValidationError: If any required field is missing or invalid.
        """
        if not base_url:
            raise ValidationError("base_url is required")
        if not tenant:
            raise ValidationError("tenant is required")
        if not client_id:
            raise ValidationError("client_id is required")
        if not client_secret:
            raise ValidationError("client_secret is required")
        if not refresh_token:
            raise ValidationError("refresh_token is required")

        self.base_url = base_url
        self.tenant = tenant
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token

    def token_endpoint(self) -> str:
        """
        Get the OAuth token endpoint URL.

        Returns:
            Full URL to the token endpoint.
        """
        return f"https://{self.base_url}/ccx/oauth2/{self.tenant}/token"


class RaaSResponse:
    """RaaS API response value object."""

    def __init__(self, format: str, data: Any, status_code: int):
        """
        Initialize RaaS response.

        Args:
            format: Response format (json, csv, xml)
            data: Parsed response data
            status_code: HTTP status code
        """
        self.format = format
        self.data = data
        self.status_code = status_code


# -------------------------
# Domain: Domain Logic
# -------------------------


def detect_format_from_url(url: str) -> str:
    """
    Detect desired format from URL query parameter.

    Args:
        url: RaaS URL with optional format query parameter.

    Returns:
        Format string: 'json', 'csv', or 'xml'. Defaults to 'csv' if
        not specified.
    """
    parsed = urlparse(url)
    qs = parse_qs(parsed.query or "")
    fmt = qs.get("format", ["csv"])[0].lower()
    if fmt not in {"json", "csv", "xml"}:
        fmt = "csv"
    return fmt


def build_raas_url(
    base_url: str,
    tenant: str,
    owner: str,
    report_name: str,
    format: str = "csv",
) -> str:
    """
    Build RaaS report URL from components.

    Args:
        base_url: Workday base URL (e.g., wd2-impl-services1.myworkday.com)
        tenant: Workday tenant identifier
        owner: Report owner identifier
        report_name: Report name identifier
        format: Report format ('json', 'csv', or 'xml'). Defaults to 'csv'.

    Returns:
        Full RaaS report URL with format query parameter.

    Raises:
        ValidationError: If format is invalid.
    """
    if format not in {"json", "csv", "xml"}:
        raise ValidationError(
            f"Invalid format '{format}'. Must be 'json', 'csv', or 'xml'."
        )

    # Workday RaaS URL format:
    # https://{base_url}/ccx/service/customreport2/{tenant}/{owner}/{report_name}?format={format}
    url = (
        f"https://{base_url}/ccx/service/customreport2/"
        f"{tenant}/{owner}/{report_name}?format={format}"
    )
    logging.info("Built RaaS URL: %s", url)
    return url


def parse_raas_response(content: bytes, fmt: str) -> Any:
    """
    Parse RaaS content according to format.

    Args:
        content: Raw response content bytes.
        fmt: Format string ('json', 'csv', or 'xml').

    Returns:
        Parsed data:
        - json -> dict/list
        - csv -> list[dict]
        - xml -> bytes (raw; downstream can parse with lxml/PyXML)

    Raises:
        DomainError: If parsing fails for json or csv formats.
    """
    try:
        if fmt == "json":
            return json.loads(content.decode("utf-8"))
        elif fmt == "csv":
            text_stream = io.StringIO(content.decode("utf-8"))
            reader = csv.DictReader(text_stream)
            return list(reader)
        elif fmt == "xml":
            # Return raw bytes; downstream can parse with lxml/PyXML as needed
            return content
        else:
            return content
    except (json.JSONDecodeError, UnicodeDecodeError, csv.Error) as e:
        raise DomainError(f"Failed to parse {fmt} response: {e}") from e


def add_query_params_to_url(
    url: str, extra_params: Optional[Dict[str, str]] = None
) -> str:
    """
    Add or update query parameters in a URL.

    This function preserves existing query parameters and adds/updates
    new ones. Useful for adding filters, date ranges, or other
    RaaS-specific parameters.

    Args:
        url: Base URL (may already contain query parameters).
        extra_params: Optional dictionary of additional query
            parameters to add/update.

    Returns:
        URL with merged query parameters.

    Example:
        >>> add_query_params_to_url(
        ...     "https://example.com/report?format=json",
        ...     {"filter": "active", "date": "2024-01-01"}
        ... )
        'https://example.com/report?format=json&filter=active&date=2024-01-01'
    """
    if not extra_params:
        return url

    parsed = urlparse(url)
    existing_params = parse_qs(parsed.query or "", keep_blank_values=True)
    # Convert lists to single values for simplicity (first value wins)
    existing_params_simple = {
        k: v[0] if v else "" for k, v in existing_params.items()
    }

    # Merge with extra params (extra_params take precedence)
    merged_params = {**existing_params_simple, **extra_params}

    # Reconstruct URL
    new_query = urlencode(merged_params)
    new_parsed = parsed._replace(query=new_query)
    return urlunparse(new_parsed)


# -------------------------
# Infrastructure: HTTP Adapters
# -------------------------


def make_session(timeout: int = 30) -> requests.Session:
    """
    Create a requests Session with retry policy.

    Args:
        timeout: Default timeout in seconds for requests.

    Returns:
        Configured requests Session with retry adapter.
    """
    session = requests.Session()
    retries = Retry(
        total=5,
        backoff_factor=0.6,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def fetch_access_token(
    session: requests.Session,
    config: OAuthConfig,
    timeout: int = 30,
) -> Tuple[str, int]:
    """
    Exchange refresh token for an access token.

    Args:
        session: HTTP session with retry configuration.
        config: OAuth configuration.
        timeout: Request timeout in seconds.

    Returns:
        Tuple of (access_token, expires_in_seconds).

    Raises:
        TokenError: If token exchange fails.
        ValidationError: If response is invalid.
    """
    url = config.token_endpoint()
    data = {
        "grant_type": "refresh_token",
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "refresh_token": config.refresh_token,
    }

    logging.info("Requesting access token from: %s", url)

    try:
        resp = session.post(url, data=data, timeout=timeout)
        resp.raise_for_status()
    except (HTTPError, Timeout, ConnectionError, RequestException) as e:
        error_msg = f"Token request failed: {e}"
        logging.error(error_msg)
        if hasattr(e, "response") and e.response is not None:
            logging.error(
                "Response status: %s, body: %s",
                e.response.status_code,
                e.response.text,
            )
        raise TokenError(error_msg) from e

    try:
        payload = resp.json()
    except json.JSONDecodeError as e:
        error_msg = f"Invalid JSON response from token endpoint: {e}"
        logging.error(error_msg)
        raise TokenError(error_msg) from e

    if "access_token" not in payload:
        error_msg = f"Token response missing 'access_token': {payload}"
        logging.error(error_msg)
        raise ValidationError(error_msg)

    access_token = payload["access_token"]
    expires_in = int(payload.get("expires_in", 3600))
    logging.info("Obtained access token (expires in %s seconds).", expires_in)
    return access_token, expires_in


def call_raas(
    session: requests.Session,
    raas_url: str,
    access_token: str,
    extra_params: Optional[Dict[str, str]] = None,
    timeout: int = 30,
) -> RaaSResponse:
    """
    Call the RaaS URL with Bearer token and return structured result.

    Args:
        session: HTTP session with retry configuration.
        raas_url: Full RaaS report URL (may include query parameters).
        access_token: OAuth Bearer token.
        extra_params: Optional additional query parameters to
            add/merge into URL.
        timeout: Request timeout in seconds.

    Returns:
        RaaSResponse object with format, data, and status_code.

    Raises:
        RaaSError: If the RaaS API call fails.
        TokenError: If authentication fails (401/403).
    """
    # Merge extra params into URL if provided
    final_url = add_query_params_to_url(raas_url, extra_params)
    fmt = detect_format_from_url(final_url)

    headers = {"Authorization": f"Bearer {access_token}"}
    logging.info("Calling RaaS URL (%s): %s", fmt.upper(), final_url)

    try:
        resp = session.get(final_url, headers=headers, timeout=timeout)
    except (Timeout, ConnectionError, RequestException) as e:
        error_msg = f"RaaS request error: {e}"
        logging.error(error_msg)
        raise RaaSError(error_msg) from e

    # Handle common auth/permission issues clearly
    if resp.status_code == 401:
        error_msg = (
            "401 Unauthorized: Access token invalid/expired or missing."
        )
        logging.error(error_msg)
        raise TokenError(error_msg)
    if resp.status_code == 403:
        error_msg = (
            "403 Forbidden: Check API Client scopes (Functional Areas), "
            "report sharing, and ISU permissions "
            "(Tenant Non-Configurable is often required)."
        )
        logging.error(error_msg)
        raise TokenError(error_msg)
    if resp.status_code >= 400:
        error_msg = f"RaaS error {resp.status_code}: {resp.text}"
        logging.error(error_msg)
        raise RaaSError(error_msg)

    try:
        result = parse_raas_response(resp.content, fmt)
    except DomainError as e:
        raise RaaSError(f"Failed to parse RaaS response: {e}") from e

    return RaaSResponse(format=fmt, data=result, status_code=resp.status_code)


# -------------------------
# Application: Use Cases
# -------------------------


def load_config_from_env() -> Tuple[OAuthConfig, str, int]:
    """
    Load configuration from environment variables.

    Reads WORKDAY_RAAS_OWNER and WORKDAY_RAAS_REPORT_NAME to construct
    the RaaS URL. Format defaults to CSV but can be overridden via
    WORKDAY_RAAS_FORMAT.

    Returns:
        Tuple of (OAuthConfig, raas_url, timeout_secs).

    Raises:
        ValidationError: If required environment variables are missing.
    """
    if not os.path.exists(".env"):
        raise ValidationError("Missing .env file")

    dotenv.load_dotenv()

    environment = os.getenv("ENVIRONMENT", "").upper()
    if not environment:
        raise ValidationError("Missing ENVIRONMENT in .env file")

    if environment == "PROD":
        base_url = os.getenv("WORKDAY_BASE_URL_PROD")
    else:
        base_url = os.getenv("WORKDAY_BASE_URL_NON_PROD")

    if not base_url:
        env_var = (
            "WORKDAY_BASE_URL_PROD"
            if environment == "PROD"
            else "WORKDAY_BASE_URL_NON_PROD"
        )
        raise ValidationError(f"Missing {env_var} in .env file")

    tenant = os.getenv("WORKDAY_TENANT")
    client_id = os.getenv("WORKDAY_CLIENT_ID")
    client_secret = os.getenv("WORKDAY_CLIENT_SECRET")
    refresh_token = os.getenv("WORKDAY_REFRESH_TOKEN")
    raas_owner = os.getenv("WORKDAY_RAAS_OWNER")
    raas_report_name = os.getenv("WORKDAY_RAAS_REPORT_NAME")
    raas_format = os.getenv("WORKDAY_RAAS_FORMAT", "csv").lower()
    timeout_secs = int(os.getenv("HTTP_TIMEOUT_SECS", "30"))

    # Validate required fields
    missing = []
    if not tenant:
        missing.append("WORKDAY_TENANT")
    if not client_id:
        missing.append("WORKDAY_CLIENT_ID")
    if not client_secret:
        missing.append("WORKDAY_CLIENT_SECRET")
    if not refresh_token:
        missing.append("WORKDAY_REFRESH_TOKEN")
    if not raas_owner:
        missing.append("WORKDAY_RAAS_OWNER")
    if not raas_report_name:
        missing.append("WORKDAY_RAAS_REPORT_NAME")

    if missing:
        raise ValidationError(
            f"Missing required environment variables: {', '.join(missing)}"
        )

    # Validate format
    if raas_format not in {"json", "csv", "xml"}:
        logging.warning(
            f"Invalid WORKDAY_RAAS_FORMAT '{raas_format}', "
            "defaulting to 'csv'"
        )
        raas_format = "csv"

    # Build RaaS URL from components
    try:
        raas_url = build_raas_url(
            base_url=base_url,
            tenant=tenant,
            owner=raas_owner,
            report_name=raas_report_name,
            format=raas_format,
        )
    except ValidationError as e:
        raise ValidationError(f"Failed to build RaaS URL: {e}") from e

    config = OAuthConfig(
        base_url=base_url,
        tenant=tenant,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
    )

    return config, raas_url, timeout_secs


def format_output(response: RaaSResponse) -> None:
    """
    Format and print RaaS response output.

    Args:
        response: RaaSResponse object to format.
    """
    fmt = response.format
    data = response.data
    logging.info("RaaS call succeeded (format=%s).", fmt)

    if fmt == "json":
        print(json.dumps(data, indent=2))
    elif fmt == "csv":
        # Print first 5 rows for quick inspection
        preview = data[:5] if isinstance(data, list) else data
        print(json.dumps(preview, indent=2))
        if isinstance(data, list):
            logging.info("CSV rows returned: %d", len(data))
    elif fmt == "xml":
        # Just show the first 200 characters
        if isinstance(data, bytes):
            sample = data[:200].decode("utf-8", errors="replace")
            print(sample + ("\n... (truncated)" if len(data) > 200 else ""))
        else:
            print(data)
    else:
        # Fallback raw
        print(data)


def load_oauth_config_from_env() -> Tuple[OAuthConfig, str, str, int]:
    """
    Load OAuth configuration from environment variables.

    Returns OAuth config, base_url, tenant, and timeout without
    requiring WORKDAY_RAAS_OWNER or WORKDAY_RAAS_REPORT_NAME.

    Returns:
        Tuple of (OAuthConfig, base_url, tenant, timeout_secs).

    Raises:
        ValidationError: If required environment variables are missing.
    """
    if not os.path.exists(".env"):
        raise ValidationError("Missing .env file")

    dotenv.load_dotenv()

    environment = os.getenv("ENVIRONMENT", "").upper()
    if not environment:
        raise ValidationError("Missing ENVIRONMENT in .env file")

    if environment == "PROD":
        base_url = os.getenv("WORKDAY_BASE_URL_PROD")
    else:
        base_url = os.getenv("WORKDAY_BASE_URL_NON_PROD")

    if not base_url:
        env_var = (
            "WORKDAY_BASE_URL_PROD"
            if environment == "PROD"
            else "WORKDAY_BASE_URL_NON_PROD"
        )
        raise ValidationError(f"Missing {env_var} in .env file")

    tenant = os.getenv("WORKDAY_TENANT")
    client_id = os.getenv("WORKDAY_CLIENT_ID")
    client_secret = os.getenv("WORKDAY_CLIENT_SECRET")
    refresh_token = os.getenv("WORKDAY_REFRESH_TOKEN")
    raas_format = os.getenv("WORKDAY_RAAS_FORMAT", "csv").lower()
    timeout_secs = int(os.getenv("HTTP_TIMEOUT_SECS", "30"))

    # Validate required fields
    missing = []
    if not tenant:
        missing.append("WORKDAY_TENANT")
    if not client_id:
        missing.append("WORKDAY_CLIENT_ID")
    if not client_secret:
        missing.append("WORKDAY_CLIENT_SECRET")
    if not refresh_token:
        missing.append("WORKDAY_REFRESH_TOKEN")

    if missing:
        raise ValidationError(
            f"Missing required environment variables: {', '.join(missing)}"
        )

    # Validate format
    if raas_format not in {"json", "csv", "xml"}:
        logging.warning(
            f"Invalid WORKDAY_RAAS_FORMAT '{raas_format}', "
            "defaulting to 'csv'"
        )
        raas_format = "csv"

    config = OAuthConfig(
        base_url=base_url,
        tenant=tenant,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
    )

    return config, base_url, tenant, timeout_secs


def fetch_raas_report(
    owner: str,
    report: str,
    extra_params: Optional[Dict[str, str]] = None,
    output_file: Optional[str] = None,
    format: str = "csv",
) -> Optional[pd.DataFrame]:
    """
    Fetch a RaaS report and return as pandas DataFrame or write to file.

    This function orchestrates the full workflow: loads OAuth configuration,
    fetches an access token, calls the RaaS API, and either returns a pandas
    DataFrame or writes the output to a file.

    Args:
        owner: Report owner identifier.
        report: Report name identifier.
        extra_params: Optional dictionary of additional query parameters
            to pass to the RaaS API (e.g., filters, date ranges).
        output_file: Optional file path to write output. If provided, the
            data will be written to this file. If None, returns a pandas
            DataFrame. File format is determined by extension (.csv, .json,
            .xml) or defaults to CSV.
        format: Report format ('json', 'csv', or 'xml'). Defaults to 'csv'.
            Ignored if output_file has a recognized extension.

    Returns:
        pandas DataFrame if output_file is None, otherwise None (data is
        written to file).

    Raises:
        ValidationError: If configuration is invalid or format is unsupported.
        TokenError: If OAuth token exchange fails.
        RaaSError: If RaaS API call fails.
        InfraError: If file I/O operations fail.

    Example:
        >>> # Return as DataFrame
        >>> df = fetch_raas_report("owner_id", "report_name")
        >>> print(df.head())

        >>> # Write to CSV file
        >>> fetch_raas_report(
        ...     "owner_id",
        ...     "report_name",
        ...     output_file="output.csv",
        ...     extra_params={"filter": "active"}
        ... )
    """
    # Load OAuth configuration from environment
    try:
        config, base_url, tenant, timeout_secs = load_oauth_config_from_env()
    except ValidationError as e:
        logging.error("Configuration error: %s", e)
        raise

    # Determine output format from file extension if output_file provided
    output_format = format
    if output_file:
        file_ext = Path(output_file).suffix.lower()
        if file_ext == ".csv":
            output_format = "csv"
        elif file_ext == ".json":
            output_format = "json"
        elif file_ext == ".xml":
            output_format = "xml"

    # Build RaaS URL
    try:
        raas_url = build_raas_url(
            base_url=base_url,
            tenant=tenant,
            owner=owner,
            report_name=report,
            format=output_format,
        )
    except ValidationError as e:
        raise ValidationError(f"Failed to build RaaS URL: {e}") from e

    # Create HTTP session
    session = make_session(timeout=timeout_secs)

    # Fetch access token
    try:
        access_token, expires_in = fetch_access_token(
            session, config, timeout=timeout_secs
        )
    except (TokenError, ValidationError) as e:
        logging.error("Failed to obtain access token: %s", e)
        raise

    # Optional: preemptive refresh if near expiry
    if expires_in < 60:
        logging.warning(
            "Access token expires soon (<60s). "
            "Consider refreshing proactively."
        )

    # Call RaaS API
    try:
        response = call_raas(
            session,
            raas_url,
            access_token,
            extra_params=extra_params,
            timeout=timeout_secs,
        )
    except (RaaSError, TokenError) as e:
        logging.error("Failed to call RaaS: %s", e)
        raise

    # Convert response to DataFrame or write to file
    fmt = response.format
    data = response.data

    if output_file:
        # Write to file
        try:
            if fmt == "csv":
                # Convert list of dicts to DataFrame, then write CSV
                if isinstance(data, list):
                    df = pd.DataFrame(data)
                    df.to_csv(output_file, index=False)
                else:
                    raise InfraError(
                        f"Unexpected CSV data type: {type(data)}"
                    )
            elif fmt == "json":
                # Write JSON (preserve structure)
                with open(output_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
            elif fmt == "xml":
                # Write XML as bytes
                if isinstance(data, bytes):
                    with open(output_file, "wb") as f:
                        f.write(data)
                else:
                    with open(output_file, "w", encoding="utf-8") as f:
                        f.write(str(data))
            else:
                raise InfraError(f"Unsupported format for file output: {fmt}")

            logging.info("Wrote RaaS report to: %s", output_file)
            return None
        except (IOError, OSError) as e:
            error_msg = f"Failed to write output file '{output_file}': {e}"
            logging.error(error_msg)
            raise InfraError(error_msg) from e
    else:
        # Return as DataFrame
        try:
            if fmt == "csv":
                if isinstance(data, list):
                    return pd.DataFrame(data)
                else:
                    raise InfraError(
                        f"Cannot convert CSV data to DataFrame: "
                        f"expected list, got {type(data)}"
                    )
            elif fmt == "json":
                # Try to normalize JSON to DataFrame
                if isinstance(data, list):
                    return pd.DataFrame(data)
                elif isinstance(data, dict):
                    # If it's a dict, try to extract a list from common keys
                    if "Report_Entry" in data:
                        return pd.DataFrame(data["Report_Entry"])
                    elif "data" in data:
                        return pd.DataFrame(data["data"])
                    else:
                        # Convert single dict to single-row DataFrame
                        return pd.DataFrame([data])
                else:
                    raise InfraError(
                        f"Cannot convert JSON data to DataFrame: "
                        f"unexpected type {type(data)}"
                    )
            elif fmt == "xml":
                # XML cannot be easily converted to DataFrame without parsing
                raise InfraError(
                    "XML format cannot be converted to DataFrame. "
                    "Please specify output_file to save XML data."
                )
            else:
                raise InfraError(
                    f"Unsupported format for DataFrame conversion: {fmt}"
                )
        except Exception as e:
            error_msg = f"Failed to convert response to DataFrame: {e}"
            logging.error(error_msg)
            raise InfraError(error_msg) from e


# -------------------------
# Application: Main Entry Point
# -------------------------


def main() -> None:
    """
    Main entry point: fetch OAuth token and call RaaS API.

    Supports extra query parameters via WORKDAY_RAAS_EXTRA_PARAMS
    environment variable (JSON format, e.g.,
    '{"filter": "active", "date": "2024-01-01"}').

    Exit codes:
        0: Success
        1: Token or RaaS API error
        2: Configuration/validation error
    """
    # Setup logging
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    # Load configuration
    try:
        config, raas_url, timeout_secs = load_config_from_env()
    except ValidationError as e:
        logging.error("Configuration error: %s", e)
        sys.exit(2)

    # Parse extra params from environment if provided
    extra_params: Optional[Dict[str, str]] = None
    extra_params_str = os.getenv("WORKDAY_RAAS_EXTRA_PARAMS")
    if extra_params_str:
        try:
            extra_params = json.loads(extra_params_str)
            if not isinstance(extra_params, dict):
                logging.warning(
                    "WORKDAY_RAAS_EXTRA_PARAMS must be a JSON object, "
                    "ignoring"
                )
                extra_params = None
            else:
                # Convert all values to strings for URL encoding
                extra_params = {k: str(v) for k, v in extra_params.items()}
                logging.info("Loaded extra RaaS parameters: %s", extra_params)
        except json.JSONDecodeError as e:
            logging.warning(
                "Invalid JSON in WORKDAY_RAAS_EXTRA_PARAMS: %s, ignoring", e
            )

    # Create HTTP session
    session = make_session(timeout=timeout_secs)

    # Fetch access token
    try:
        access_token, expires_in = fetch_access_token(
            session, config, timeout=timeout_secs
        )
    except (TokenError, ValidationError) as e:
        logging.error("Failed to obtain access token: %s", e)
        sys.exit(1)

    # Optional: preemptive refresh if near expiry
    if expires_in < 60:
        logging.warning(
            "Access token expires soon (<60s). "
            "Consider refreshing proactively."
        )

    # Call RaaS API
    try:
        response = call_raas(
            session,
            raas_url,
            access_token,
            extra_params=extra_params,
            timeout=timeout_secs,
        )
    except (RaaSError, TokenError) as e:
        logging.error("Failed to call RaaS: %s", e)
        sys.exit(1)

    # Format and output result
    format_output(response)


if __name__ == "__main__":
    main()
