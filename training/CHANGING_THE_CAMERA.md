# Changing to the Global Shutter camera and 8-50 mm lens

**Short answer:** the method and network stay the same. What matters to the model is **how many pixels wide a leaf is**.
Aim for 15 pixels, and at least 10. The camera change mostly affects zoom, flying height, path spacing and settings,
followed by retraining on photos from the new camera.

All figures here are calculations from published specifications, assuming leaves 15 mm wide. Check them on the ground
with a ruler before flying.

## Both cameras compared

| | Current 5 MP camera (OV5647) | Global Shutter camera (IMX296) |
|---|---|---|
| Photo size | 1920x1080 (previously 1280x720); up to 2592x1944 | 1456x1088 |
| Lens | Fixed, 3.6 mm | 8-50 mm zoom, set by hand |
| Moving photos | Rolling shutter: can skew the picture | No skew; motion blur still needs a fast shutter |
| Highest flight for 10-pixel leaves | 3.9 m at 1920x1080* | 3.5 m at 8 mm; 7 m at 16 mm |
| Ground width at that height | 2.9 m at 1920x1080 | 2.2 m at any zoom |

\* The Pi confirmed that it uses the middle 1928x1080 pixels of the sensor. With the published 3.6 mm lens and 1.4 micron
pixels, that gives a view of 41 x 24 degrees. The height still assumes 15 mm leaves.

**The Global Shutter camera lets you fly higher, but it does not cover more ground.** It has fewer pixels across, so at
the same leaf detail its strip is narrower than the current camera's at 1920x1080.

## Which zoom to use

| Zoom | View (across x along) | Height for 15 px leaves | Height for 10 px leaves | Ground seen from 5 m |
|---:|---|---:|---:|---|
| 8 mm | 35 x 26 degrees | 2.3 m | 3.5 m | 3.1 x 2.4 m |
| 12 mm | 24 x 18 degrees | 3.5 m | 5.2 m | 2.1 x 1.6 m |
| **16 mm** | **18 x 13 degrees** | **4.6 m** | **7.0 m** | **1.6 x 1.2 m** |
| 25 mm | 12 x 9 degrees | 7.2 m | 10.9 m | 1.0 x 0.8 m |
| 50 mm | 6 x 4 degrees | 14.5 m | 21.7 m | 0.5 x 0.4 m |

**Start with 16 mm at about 5 m** (leaves about 14 pixels wide). Avoid 25-50 mm for surveys: the strip is very narrow,
and small movements of the drone blur the photo.

## What to change

### Hardware
- **Weight:** the lens is listed at 148-175 g, before the camera and mount. Check payload, balance and flight time.
- **Mount:** hold the lens itself, not only the camera board, and isolate it from vibration.
- **Lens rings:** set zoom, focus and aperture on the ground at the real flying distance, then lock the screws. Nothing
  can adjust them in flight.
- **Connection:** the Pi 4 has one camera connector, so this camera replaces the current one.

### Pi settings (`/etc/agridrone/rpi.env`), for 16 mm
```
CAMERA_WIDTH=1456
CAMERA_HEIGHT=1088
CAMERA_ALONG_TRACK_FOV_DEG=13.4
CAPTURE_OVERLAP=0.30
DETECTION_TILE_PX=224
```
This gives 24 squares per photo instead of 15, so checking takes about 1.6 times as long. The present overlap of 70% would
need a photo roughly every 0.35 m, which is probably too fast for the Pi.

### Pi code
- **Set the shutter in the dashboard's Camera tab.** Auto picks it from the height, speed and light. At 2 m/s and 5 m, one pixel is about
  1.1 mm of ground, so keeping blur to one pixel needs about 1/1900 s, or half that at 1 m/s.
- The rest of the capture and detection code should work unchanged, but has not been tried with this camera.

### Dashboard
- Set `CAMERA_ACROSS_TRACK_FOV_DEG=17.8` and `CAMERA_VIEW_ALONG_TRACK_DEG=13.4`, so scanned area is right.
- Set **Path spacing** to about 1.2 m for 16 mm at 5 m. The default of 3.2 m would leave wide gaps.
- Expect longer flights, because there are more passes over the same field.

### Model
1. Keep the same network, square size, classes and scripts.
2. Photograph the same healthy and sick patches with the new camera at its real height and zoom.
3. Test version 2 on those photos first. It may partly carry over if leaves are 10-30 pixels wide.
4. Retrain with them, because colour, sharpness and noise will differ. Keep one field or flight only for testing.
5. **Keep the zoom fixed afterwards.** Changing zoom or height changes leaf size, like changing the camera.

## Before buying

- **Test the current camera at 1920x1080 in the field first.** It is installed, but has not taken a daylight photo yet.
- **Consider the Raspberry Pi HQ camera** (IMX477) with the same lens. It has far more pixels, so it could cover a wider
  strip at the same detail. It has a rolling shutter, so it needs a fast shutter speed and slow flight.
- Choose the Global Shutter camera if skewed photos from fast movement or vibration prove to be the real problem.

## Sources

- [Raspberry Pi Global Shutter Camera](https://www.raspberrypi.com/products/raspberry-pi-global-shutter-camera/)
- [Waveshare IMX296 camera](https://www.waveshare.com/product/raspberry-pi/imx296-global-camera-a.htm)
- [Arducam 8-50 mm lens](https://www.arducam.com/arducam-8-50mm-varifocal-c-mount-lens-for-raspberry-pi-hq-camera-with-c-cs-adapter-ln057.html)
- [Waveshare 8-50 mm lens](https://www.waveshare.com/8-50mm-Zoom-Lens-for-Pi.htm)
