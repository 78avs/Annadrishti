# Connecting the Pi and the PC

The PC reaches the Pi through [Tailscale](https://tailscale.com), a private encrypted network. It works over home Wi-Fi and over 4G in the field.

## Tailscale

1. Create a Tailscale account and install it on the PC from <https://tailscale.com/download>. Sign in.
2. On the Pi, install it and sign in to the **same account**:

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```

3. Show the Pi's address, which starts with `100.`:

   ```bash
   tailscale ip -4
   ```

4. In the Tailscale admin page, turn off key expiry for the Pi. Otherwise it disconnects after some months until you sign in again.

## 4G in the field

The Pi needs its own internet connection away from Wi-Fi.

- **Simplest:** a USB 4G stick or phone that appears to the Pi as a normal network connection.
- **4G modem boards** (such as SimTech): these need the APN from your mobile provider. Try NetworkManager first, replacing `YOUR_APN`:

  ```bash
  sudo nmcli connection add type gsm ifname '*' con-name 4g apn YOUR_APN
  sudo nmcli connection up 4g
  ```

If `mmcli -L` doesn't list the modem, NetworkManager can't use it. The original build's SimTech modem (USB `1e0e:9001`) had this problem. For a modem that appears as `/dev/cdc-wdm0` and `wwan0`, use the included service instead. Run this from the project folder on the Pi, with your provider's APN:

```bash
sudo apt install -y libqmi-utils curl
sudo systemctl disable --now ModemManager
printf 'APN=YOUR_APN\nIP_TYPE=4\nPROFILE=auto\n' | sudo tee /etc/qmi-network.conf
sudo install -m 0755 raspberry_pi/4g_modem/qmi-connection /usr/local/sbin/
sudo install -m 0644 raspberry_pi/4g_modem/qmi-connection.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now qmi-connection
journalctl -u qmi-connection -f
```

After up to two minutes it should say `4G is working`. It checks the link every 20 seconds, reconnects when it drops, and uses Wi-Fi meanwhile.

The Pi has no clock battery, so this service also sets the time once after each start. If the time is wrong, the dashboard treats live data as old and shows the drone as OFFLINE. Check it with `date -u`, and set it with `sudo qmi-connection sync-clock`.

Website names may not resolve on 4G alone. The drone doesn't need them, but updates do. To fix it, add a global nameserver (such as `1.1.1.1`) on the DNS page of the Tailscale admin site, and turn on "Override local DNS" if it is offered.

To check it, take the Pi out of Wi-Fi range and see whether the dashboard still shows it as online.

## If the Pi is online but connections hang

Another VPN on the PC, such as Cloudflare WARP, can drop the larger packets going to the Pi. SSH then stops before asking for a password. Disconnect the other VPN while using the dashboard.

## Without Tailscale

You can use the Pi's Wi-Fi address on a private network you trust. The link is then **not encrypted** and works only on that network:

```bash
PI_ADDRESS=192.168.1.50 bash raspberry_pi/first_time_install.sh
```
