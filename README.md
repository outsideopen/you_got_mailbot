# You Got Mailbot

Mailbox camera code for a Raspberry Pi Zero W and Camera V2, originally by
Braedan Kennedy. Detects the mailbox opening by brightness, looks for a face,
and posts a photograph to the `mailbot` Slack channel even if no face is found.

## Runtime

This checkout includes the S3 publishing path already used on the office Pi,
instead of reverting it to the original Google Drive implementation. The legacy
`gdrive/` code is retained but no longer imported by the bot.

Dependencies: OpenCV 3.4+ (`cv2`), NumPy, legacy `picamera`, `boto3`, and
**`slackclient` 1.x**. Code remains compatible with the existing Python 3.5 Pi.
The inspected Pi has OpenCV 3.4.4, NumPy 1.12.1, picamera 1.13, boto3 1.16.63,
botocore 1.19.63, and slackclient 1.3.2; no dependency upgrades are needed to
apply this repair. Raspbian Stretch and Python 3.5 are end-of-life: migrating
to a supported OS/camera stack is a separate follow-up, not an in-place pip upgrade.

Enable the legacy camera interface in `raspi-config`. Keep the bot token in
`slack/token`, with permission to post to `mailbot`. AWS credentials remain in
the Pi user's existing AWS configuration. `publisher/s3.py` uses the existing
`oo-prod-mailbot` bucket and public-read JPEGs so Slack can fetch the images.
This preserves the existing photo visibility; do not commit credentials or photos.

The OpenCV Caffe face detector uses the two model files in `camera/`. Its
confidence threshold remains 0.96, camera rotation 90 degrees, and door
brightness threshold 100.

## Reliability changes

- Capture at 5 fps and sample fresh frames at 2 fps, rather than repeatedly
  processing the same frame in a busy loop. Two samples confirm door transitions.
- Hold at most 20 open-door frames (about 18 MiB of pixels). Search at most
  three representative frames, with a 20-second budget checked between DNN
  calls. A single inference can exceed that budget on a Pi Zero.
- Fail on camera-thread errors or a 10-second wait without a fresh frame.
- Bound S3/Slack request timeouts, check Slack's `ok` response, and retain
  failed posts in `camera/image/pending/` for retry every 60 seconds, including
  after app restarts. Up to 100 images are queued; a full outbox raises a
  visible error instead of silently deleting older photos. Investigate failed
  publishing before this limit is reached. A Slack timeout after server-side
  acceptance can produce a duplicate post on retry (at-least-once delivery).
- Flush logs immediately, rotate the app log to about 4 MiB total, and record
  a health line every minute, including brightness and queue size.
- Run under systemd with automatic restarts and a 120-second watchdog. Only
  the main thread, after fresh frames or completed processing/network work,
  reports progress. A hung native camera/DNN call cannot be masked by a separate
  heartbeat thread. This restarts the **app**, not the entire Pi.

Run manually from the checkout root with `python3 -u main.py`, but do not run
a manual instance alongside the systemd service: both would try to own the camera.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

These standard-library tests mock camera, OpenCV, AWS, and Slack. They require
no Pi hardware, third-party packages, or credentials and do not post messages.
They also run on the Pi's Python 3.5.

## Deploying to the existing Pi

See [deploy/README.md](deploy/README.md) for backup, transfer, service installation,
removing the two-hour reboot workaround, verification, and rollback. Merely
committing these changes does not change the running Pi.

## Acknowledgements

3D printed case credit to Superrei:
https://www.thingiverse.com/thing:1595429

Thanks to Adrian at PyImageSearch for the face-detection tutorial:
https://www.pyimagesearch.com/2018/02/26/face-detection-with-opencv-and-deep-learning/
