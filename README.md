# Workday OAuth + RaaS Fetcher

A Python library for authenticating with Workday using OAuth 2.0 and fetching RaaS (Report as a Service) reports. Supports automatic token refresh, retry logic with exponential backoff, and flexible output formats (CSV, JSON, XML).

## Table of Contents

- [Overview](#overview)
- [OAuth 2.0 Authentication Pattern](#oauth-20-authentication-pattern)
- [Setup](#setup)
- [Configuration](#configuration)
- [Troubleshooting Checklist](#troubleshooting-checklist)
- [Usage](#usage)
- [OAuth vs Basic Auth: Pros and Cons](#oauth-vs-basic-auth-pros-and-cons)
- [Error Handling](#error-handling)
- [Architecture](#architecture)

## Overview

This library implements OAuth 2.0 authentication with Workday's API, specifically designed for accessing RaaS reports. It handles the complete authentication flow, including token refresh, and provides a clean interface for fetching reports as pandas DataFrames or writing them to files.

## OAuth 2.0 Authentication Pattern

### How It Works

The library uses **OAuth 2.0 with Refresh Tokens**, following this flow:

1. **Initial Setup**: You configure a `refresh_token` (obtained once from Workday during initial OAuth setup)
2. **Token Exchange**: On each API call, the library automatically:
   - Exchanges the refresh token for a short-lived `access_token`
   - Uses the access token as a Bearer token in API requests
   - Handles token expiration and refresh automatically
3. **API Calls**: All RaaS API calls include the Bearer token in the `Authorization` header

### Token Lifecycle

```
Refresh Token (long-lived, stored in .env)
    ↓
Exchange for Access Token (short-lived, ~3600s)
    ↓
Use Access Token in API Requests
    ↓
Token Expires → Automatically Refresh on Next Request
```

### Security Model

- **Refresh Token**: Long-lived credential stored securely in `.env` file
- **Access Token**: Short-lived (typically 1 hour), automatically refreshed
- **No Credentials in Code**: All secrets loaded from environment variables
- **Bearer Token Authentication**: Tokens sent in HTTP headers, not URL parameters

## Setup

### Prerequisites

- Python 3.7+
- Workday OAuth credentials (Client ID, Client Secret, Refresh Token)
- Access to Workday RaaS reports

### Installation

```bash
# Install dependencies
pip install -r requirements.txt
```

### Required Packages

- `requests` - HTTP client with retry support
- `dotenv` - Environment variable management
- `pandas` - DataFrame support for report data

## Configuration

Create a `.env` file in the project root with the following variables:

```bash
# Environment (PROD or non-PROD)
ENVIRONMENT=PROD

# Workday Base URLs
WORKDAY_BASE_URL_PROD=wd2-impl-services1.myworkday.com
WORKDAY_BASE_URL_NON_PROD=wd2-impl-services1.myworkday.com

# OAuth Credentials
WORKDAY_TENANT=your_tenant_id
WORKDAY_CLIENT_ID=your_client_id
WORKDAY_CLIENT_SECRET=your_client_secret
WORKDAY_REFRESH_TOKEN=your_refresh_token

# Optional: Default RaaS Configuration (for main() entry point)
WORKDAY_RAAS_OWNER=ISU_IHD003
WORKDAY_RAAS_REPORT_NAME=CR_IHD003a_Distribution_Lists_Student
WORKDAY_RAAS_FORMAT=csv

# Optional: Additional Query Parameters (JSON format)
WORKDAY_RAAS_EXTRA_PARAMS={"filter": "active", "date": "2024-01-01"}

# Optional: HTTP Configuration
HTTP_TIMEOUT_SECS=30
LOG_LEVEL=INFO
```

### Obtaining OAuth Credentials


#### ✅ **Step 1: Enable OAuth for Your Tenant**

1.  Log in to Workday with **Administrator credentials**.
2.  Search for **Edit Tenant Setup – Security**.
3.  Scroll to **OAuth 2.0 Settings** and check **OAuth 2.0 Clients Enabled**.
    *   This activates OAuth functionality for your tenant. [\[upptalk.com\]](https://upptalk.com/registering-api-clients-in-workday-simplifying-integrations-with-secure-authentication/)

***

#### ✅ **Step 2: Register an API Client for Integrations**

1.  Search for **Register API Client for Integrations**.
2.  Fill in:
    *   **Client Name**: A descriptive name (e.g., `RaaS_OAuth_Client`).
    *   **Grant Type**: Typically **Authorization Code** or **Client Credentials** (for server-to-server).
    *   **Access Token Type**: Bearer.
    *   **Refresh Token**: Enable **Non-Expiring Refresh Token** if needed.
    *   **Scope (Functional Areas)**: Add all areas relevant to your RaaS reports (e.g., Staffing, Reporting, Tenant Non-Configurable).
3.  Click **OK** and save the **Client ID** and **Client Secret**. [\[help.merge.dev\]](https://help.merge.dev/articles/9891389-workday-how-do-i-link-using-oauth), [\[learn.microsoft.com\]](https://learn.microsoft.com/en-us/viva/learning/workday-generate-connection-parameters)

***

#### ✅ **Step 3: Generate a Refresh Token**

1.  Search for **View API Clients**.
2.  Select your registered client.
3.  From the ellipsis menu, choose **Manage Refresh Tokens for Integrations**.
4.  Assign an **Integration System User (ISU)** and click **Generate New Refresh Token**.
5.  Copy the **Refresh Token** for later use. [\[learn.microsoft.com\]](https://learn.microsoft.com/en-us/viva/learning/workday-generate-connection-parameters)

***

#### ✅ **Step 4: Configure Your RaaS Reports**

1.  Create an **Advanced Custom Report** in Workday:
    *   Search for **Create Custom Report**.
    *   Set **Report Type** to **Advanced**.
    *   Check **Enable as Web Service**.
    *   Add required fields and filters.
2.  Share the report with your **Integration System User**.
3.  Get the **Web Service URL**:
    *   Navigate to **Actions → Web Service → View URLs**.
    *   Copy the **CSV or XML URL** for API calls. [\[docs.getdx.com\]](https://docs.getdx.com/workday-raas/), [\[reco.ai\]](https://www.reco.ai/hub/workday-raas-reporting-as-a-service)

***

#### ✅ **Step 5: Obtain OAuth Token**

Use the token endpoint to exchange credentials for an access token:

**Example cURL for Refresh Token Grant:**

```bash
curl --location --request POST 'https://{BASE_URL}/ccx/oauth2/{TENANT}/token' \
--header 'Content-Type: application/x-www-form-urlencoded' \
--data-urlencode 'grant_type=refresh_token' \
--data-urlencode 'client_id=YOUR_CLIENT_ID' \
--data-urlencode 'client_secret=YOUR_CLIENT_SECRET' \
--data-urlencode 'refresh_token=YOUR_REFRESH_TOKEN'
```

This returns a **Bearer token** to use in the `Authorization` header for RaaS calls. [\[stackoverflow.com\]](https://stackoverflow.com/questions/78207028/workday-rest-api-authentication), [\[github.com\]](https://github.com/Workday/raas-python)

***

#### ✅ **Step 6: Call the RaaS Endpoint**

Include the token in your request:

```bash
curl --location 'https://{BASE_URL}/ccx/service/customreport2/{TENANT}/{ISU_NAME}/{REPORT_NAME}' \
--header 'Authorization: Bearer YOUR_ACCESS_TOKEN'
```

Ensure the API Client has **scope permissions** for the report’s functional areas; missing scopes often cause “task not authorized” errors. [\[reddit.com\]](https://www.reddit.com/r/workday/comments/1dg0oko/oauth_vs_basic_auth_for_raas_calls/)

***

#### **Best Practices**

*   Always use **HTTPS** for token and report calls.
*   Rotate refresh tokens periodically if not set to non-expiring.
*   Add **Tenant Non-Configurable** functional area to avoid authorization issues.
*   Test with Postman or Python (Workday provides a [raas-python client](https://github.com/Workday/raas-python) for automation). [\[github.com\]](https://github.com/Workday/raas-python)

## Troubleshooting Checklist

### 10-point fix checklist

1.  **Confirm the RaaS URL’s “username” segment**
    *   Format:  
        `https://{BASE_URL}/ccx/service/customreport2/{TENANT}/{USERNAME}/{REPORT_NAME}[?format=json]`
    *   **{USERNAME} must be** either the **owner of the report** or explicitly listed in **Authorized Users** on the report’s **Share** tab—and it should **match the ISU** you used when you **generated the refresh token**.  
        If the URL uses a different user, Workday can throw the same “task not authorized” error.

2.  **Share the report with the ISU**
    *   In the report’s **Share** tab, add the **Integration System User** (the one used in **Manage Refresh Tokens**) to **Authorized Users**.
    *   Re-test. 
3.  **Make the ISU the report owner (optional but very effective)**
    *   Assign report **ownership** to the ISU that holds the refresh token. Ownership + sharing removes ambiguity in authorization.

4.  **Add the right Functional Areas (Scopes) to the API Client**
    *   In **Register API Client for Integrations**, include the Functional Areas that secure the report’s **data source** (e.g., **Staffing**, **Organizations and Roles**, **Learning Core**, etc.) **and** add **Tenant Non-Configurable** (commonly missed; fixes many “task not authorized” cases). [\[distologystudios.com\]](https://distologystudios.com/blog/the-difference-between-basic-auth-and-oauth/), [\[suretysystems.com\]](https://www.suretysystems.com/insights/maximize-effiency-with-workday-raas-for-seamless-data-integration/)

5.  **Include “Workday-owned” scope when appropriate**
    *   Many integrations recommend selecting **Include Workday Owned Scope** when registering the client to avoid authorization gaps across internal report tasks. [\[upptalk.com\]](https://upptalk.com/integration-service-workday-rest-api-authentication/)

6.  **Verify the ISU’s Domain Security policies**
    *   The ISU must have **Get access** to the domains that secure the columns/objects in your report.
    *   Use **View Security for Securable Item** to locate missing domains and then **Maintain Domain Permissions for Security Group** to grant them. Finally **Activate Pending Security Policy Changes**.

7.  **Double-check the token lineage**
    *   Confirm your **refresh token** was generated under **Manage Refresh Tokens for Integrations** for the **same ISU** you’re using in the report URL. If you generated the token for the wrong account, Workday evaluates the task against that other principal. [\[suretysystems.com\]](https://www.suretysystems.com/insights/maximize-effiency-with-workday-raas-for-seamless-data-integration/)

8.  **Confirm OAuth grant choice & ISU settings**
    *   For **refresh-token flow** (server-to-server), the ISU does **not** need UI sessions.
    *   If you used **Authorization Code grant** via an interactive flow, ensure the account aligns with the report URL principal. Vendor docs that require “UI sessions” are specifically for **auth-code** flows; refresh-token integration via **Manage Refresh Tokens** is non-interactive.

9.  **Test a minimal report**
    *   Create a tiny Advanced report with one harmless field (e.g., Worker ID), enable as Web Service, share to the ISU, and call it with the same token.
    *   If this works, the issue is **domain/security for specific columns** in your original report; add the missing domain permissions to the ISU’s security group.

10. **Confirm endpoint and format**

*   Use your tenant’s correct **token endpoint**:  
    `https://{BASE_URL}/ccx/oauth2/{TENANT}/token`
*   Append `?format=json` to the RaaS call during testing (easier to inspect). [\[workdayinsight.com\]](https://workdayinsight.com/understanding-workday-integration-security/)

## Usage

### Basic Usage: Fetch Report as DataFrame

```python
from wd_oauth_raas import fetch_raas_report

# Fetch report and return as pandas DataFrame
df = fetch_raas_report(
    owner="ISU_IHD003",
    report="CR_IHD003a_Distribution_Lists_Student",
    format="csv"
)

print(df.head())
print(f"Total rows: {len(df)}")
```

### Write Report to File

```python
from wd_oauth_raas import fetch_raas_report

# Write to CSV file
fetch_raas_report(
    owner="ISU_IHD003",
    report="CR_IHD003a_Distribution_Lists_Student",
    output_file="output.csv",
    format="csv"
)

# Write to JSON file
fetch_raas_report(
    owner="ISU_IHD003",
    report="CR_IHD003a_Distribution_Lists_Student",
    output_file="output.json",
    format="json"
)
```

### Using Extra Parameters

```python
from wd_oauth_raas import fetch_raas_report

# Add query parameters for filtering
df = fetch_raas_report(
    owner="ISU_IHD003",
    report="CR_IHD003a_Distribution_Lists_Student",
    extra_params={
        "filter": "active",
        "start_date": "2024-01-01",
        "end_date": "2024-12-31"
    }
)
```

### Command-Line Usage

```bash
# Run with default configuration from .env
python wd_oauth_raas.py

# Set extra parameters via environment variable
export WORKDAY_RAAS_EXTRA_PARAMS='{"filter": "active"}'
python wd_oauth_raas.py
```

## OAuth vs Basic Auth: Pros and Cons

### OAuth 2.0 (Current Implementation)

#### Pros

✅ **Enhanced Security**
- Short-lived access tokens reduce exposure window
- Refresh tokens can be revoked independently
- No password storage in applications
- Tokens are scoped to specific permissions (Functional Areas)

✅ **Better Access Control**
- Fine-grained permissions via Functional Areas
- Token revocation without changing passwords
- Audit trail of token usage
- Support for multiple applications with different scopes

✅ **Industry Standard**
- OAuth 2.0 is the modern standard for API authentication
- Better support and documentation
- Compatible with security best practices
- Works well with API gateways and proxies

✅ **Scalability**
- Tokens can be cached and reused across requests
- No per-request credential validation overhead
- Better performance for high-frequency API calls
- Supports token refresh without user interaction

✅ **Compliance & Governance**
- Easier to meet security compliance requirements
- Better integration with identity providers
- Supports multi-factor authentication flows
- Aligns with zero-trust security models

#### Cons

❌ **Initial Setup Complexity**
- Requires OAuth client configuration in Workday
- Initial authorization flow to obtain refresh token
- More moving parts (client ID, secret, refresh token)
- Steeper learning curve for developers

❌ **Token Management**
- Must handle token expiration and refresh
- Need to store refresh token securely
- Access tokens expire and require refresh logic
- More complex error handling (401/403 scenarios)

❌ **Development Overhead**
- More code required for token exchange
- Additional HTTP requests for token refresh
- Need to implement retry logic for token failures
- More complex debugging when auth fails

### Basic Authentication

#### Pros

✅ **Simplicity**
- Straightforward username/password authentication
- No token management required
- Easier to understand and implement
- Minimal setup overhead

✅ **Direct Authentication**
- Single credential (username/password)
- No intermediate token exchange
- Immediate authentication on each request
- Simpler debugging

✅ **No Token Expiration**
- Credentials don't expire (unless password changes)
- No refresh logic needed
- Predictable behavior
- Less state to manage

#### Cons

❌ **Security Risks**
- Long-lived credentials increase attack surface
- Password changes require application updates
- No granular permission control
- Credentials often stored in code or config files

❌ **Limited Access Control**
- All-or-nothing access model
- Cannot revoke access without password change
- Difficult to audit specific application access
- No scope-based permissions

❌ **Compliance Challenges**
- Harder to meet security compliance requirements
- Password rotation policies affect applications
- Less suitable for enterprise security standards
- Poor integration with identity providers

❌ **Scalability Issues**
- Password validation on every request (performance impact)
- Difficult to support multiple applications
- No token caching benefits
- Higher load on authentication servers

### Recommendation

**Use OAuth 2.0 when:**
- Building production applications
- Security and compliance are priorities
- Multiple applications need different access levels
- You need fine-grained permission control
- Long-term maintainability is important

**Consider Basic Auth when:**
- Building quick prototypes or scripts
- Security requirements are minimal
- Single application with simple access needs
- Development/testing environments only
- Legacy system integration requirements

## Error Handling

The library uses structured exception types for clear error handling:

```python
from wd_oauth_raas import (
    fetch_raas_report,
    ValidationError,
    TokenError,
    RaaSError,
    InfraError
)

try:
    df = fetch_raas_report("owner", "report")
except ValidationError as e:
    print(f"Configuration error: {e}")
except TokenError as e:
    print(f"Authentication error: {e}")
except RaaSError as e:
    print(f"API error: {e}")
except InfraError as e:
    print(f"Infrastructure error: {e}")
```

### Common Error Scenarios

- **401 Unauthorized**: Access token invalid/expired → Token refresh needed
- **403 Forbidden**: Check API Client scopes, report sharing, ISU permissions
- **ValidationError**: Missing or invalid configuration
- **TokenError**: OAuth token exchange failed
- **RaaSError**: RaaS API call failed (network, parsing, etc.)

## Architecture

The library follows a clean architecture pattern with clear separation of concerns:

- **Domain Layer**: Business logic, value objects, exceptions
- **Infrastructure Layer**: HTTP clients, I/O operations
- **Application Layer**: Use cases, orchestration

This design ensures:
- Testability (layers can be mocked)
- Maintainability (clear responsibilities)
- Extensibility (easy to add new features)

## License

See LICENSE file for details.

## Author

Mark Anderson (NosrednaKram)

