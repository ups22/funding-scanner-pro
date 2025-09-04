# n8n Server Installer with Caddy

This script automates the installation of [n8n](https://n8n.io/) on a fresh Ubuntu server using Docker and [Caddy](https://caddyserver.com/) for automatic HTTPS.

## Features

-   Installs Docker if it's not already present.
-   Sets up n8n and Caddy containers using Docker Compose.
-   Configures Caddy to act as a reverse proxy for n8n.
-   Automatically obtains and renews a free SSL certificate from [Let's Encrypt](https://letsencrypt.org/).

## Prerequisites

-   An Ubuntu server.
-   A registered domain name with DNS records pointing to your server's IP address.

## Usage

1.  **Clone the repository or download the `setup_n8n.sh` script.**

2.  **Make the script executable:**
    ```bash
    chmod +x setup_n8n.sh
    ```

3.  **Run the script:**
    ```bash
    ./setup_n8n.sh
    ```

4.  **Follow the prompts:**
    -   You will be asked to enter your domain name for n8n (e.g., `n8n.yourdomain.com`).
    -   You will be asked for an email address to be used for the Let's Encrypt SSL certificate.
    -   You will be asked for your timezone.

The script will then handle the rest. After a few minutes, your n8n instance will be available at the domain you specified.

## Configuration Files

The script will generate the following configuration files:

-   `docker-compose.yml`: Defines the n8n and Caddy services.
-   `.env`: Stores environment variables for the n8n container.
-   `caddy_config/Caddyfile`: Caddy's configuration file for reverse proxying and TLS.