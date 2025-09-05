#!/bin/bash
set -euo pipefail

# --- Welcome Message ---
echo "------------------------------------"
echo "Welcome to the n8n Server Installer!"
echo "This script will set up n8n on Ubuntu with Docker and Caddy for automatic HTTPS."
echo "------------------------------------"
echo ""

# --- Check for port conflicts ---
if ss -tuln | grep -E ':(80|443)\s' > /dev/null; then
    echo "❌ Error: Ports 80 or 443 are already in use. Stop other web servers and try again."
    exit 1
fi

# --- User Input ---
read -p "Enter the full domain for n8n (e.g., n8n.example.com): " N8N_DOMAIN
read -p "Enter your email for Let's Encrypt SSL: " EMAIL
read -p "Enter your timezone (e.g., Europe/Moscow): " TIMEZONE
read -p "Enter the username for n8n login: " N8N_USER
read -s -p "Enter the password for n8n login: " N8N_PASSWORD
echo ""
read -s -p "Confirm the password: " N8N_PASSWORD_CONFIRM
echo ""

if [ "$N8N_PASSWORD" != "$N8N_PASSWORD_CONFIRM" ]; then
    echo "❌ Error: Passwords do not match. Please run the script again."
    exit 1
fi

echo ""
echo "--- Configuration ---"
echo "n8n URL: https://${N8N_DOMAIN}"
echo "Email for SSL: ${EMAIL}"
echo "Timezone: ${TIMEZONE}"
echo "n8n User: ${N8N_USER}"
echo "---------------------"
echo ""
read -p "Press [Enter] to continue or [Ctrl+C] to cancel."

# --- Generate .env file ---
echo "--> Generating .env file..."
cat > .env << EOF
# n8n Environment Variables
N8N_HOST=${N8N_DOMAIN}
N8N_PORT=5678
N8N_PROTOCOL=https
NODE_ENV=production
TZ=${TIMEZONE}

# Basic Authentication
N8N_BASIC_AUTH_ACTIVE=true
N8N_BASIC_AUTH_USER=${N8N_USER}
N8N_BASIC_AUTH_PASSWORD=${N8N_PASSWORD}
EOF

# --- Generate Caddyfile ---
echo "--> Generating Caddyfile..."
mkdir -p caddy_config
cat > caddy_config/Caddyfile << EOF
${N8N_DOMAIN} {
    # Enable TLS and get a certificate from Let's Encrypt
    tls ${EMAIL}

    # Log requests to a file for Fail2ban
    log {
        output file /var/log/caddy/access.log {
            roll_size 10mb
            roll_keep 5
        }
        format json
    }

    # Reverse proxy requests to the n8n container
    reverse_proxy n8n:5678
}
EOF

# --- Generate docker-compose.yml file ---
echo "--> Generating docker-compose.yml file..."
cat > docker-compose.yml << 'EOF'
services:
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./caddy_config:/etc/caddy
      - caddy_data:/data
      - /var/log/caddy:/var/log/caddy

  n8n:
    image: n8nio/n8n
    restart: unless-stopped
    ports:
      - "127.0.0.1:5678:5678"
    volumes:
      - n8n_data:/home/node/.n8n
      - ./local-files:/files
    env_file:
      - ./.env

volumes:
  caddy_data:
  n8n_data:
EOF

echo "--> Configuration files created successfully!"
echo ""

# --- Install Docker ---
if ! command -v docker &> /dev/null; then
    echo "--> Docker not found. Installing Docker..."
    curl -fsSL https://get.docker.com | sh
    sudo usermod -aG docker $USER
    echo "--> Docker installed. You may need to log out and back in to run Docker without sudo."
    echo "--> Continuing with 'sudo' for this session."
else
    echo "--> Docker is already installed."
fi

# --- Install and Configure Fail2ban for Brute-Force Protection ---
echo "--> Installing and configuring Fail2ban..."
sudo apt-get update
sudo apt-get install -y fail2ban

# Create Caddy log directory on the host
sudo mkdir -p /var/log/caddy

# Create Fail2ban filter for Caddy 401 errors
cat << 'EOF' | sudo tee /etc/fail2ban/filter.d/caddy-n8n-auth.conf > /dev/null
[Definition]
failregex = ^{"ts":.*,"remote_ip":"<HOST>",.*,"status":401,.*}$
EOF

# Create Fail2ban jail configuration
cat << 'EOF' | sudo tee /etc/fail2ban/jail.d/caddy-n8n.conf > /dev/null
[caddy-n8n]
enabled  = true
port     = http,https
filter   = caddy-n8n-auth
logpath  = /var/log/caddy/access.log
maxretry = 5
bantime  = 3600
EOF

echo "--> Fail2ban configured."

# --- Create Docker Volumes ---
echo "--> Creating Docker volumes..."
sudo docker volume create n8n_data
sudo docker volume create caddy_data

# --- Start Services ---
echo "--> Starting n8n and Caddy services with Docker Compose..."
sudo docker compose up -d

echo "--> Restarting and enabling Fail2ban service..."
sudo systemctl restart fail2ban
sudo systemctl enable fail2ban

# --- Final Message ---
echo ""
echo "-------------------------------------"
echo "🎉 SUCCESS! 🎉"
echo ""
echo "Your n8n server is starting up and is protected with a password."
echo "It will be available at: https://${N8N_DOMAIN}"
echo ""
echo "Additionally, Fail2ban has been configured to protect against brute-force attacks."
echo "IP addresses will be banned for 1 hour after 5 failed login attempts."
echo ""
echo "Please allow 1-2 minutes for the server to start and for the SSL certificate to be issued."
echo "-------------------------------------"
