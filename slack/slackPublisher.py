from slackclient import SlackClient


class Spublisher:
    """Report API failures instead of silently dropping notifications."""
    def __init__(self):
        print("initializing Slack API...")
        with open("slack/token") as token_file:
            self.client = SlackClient(token_file.read().strip())

    def post(self, url, location="mailbot", message="mail!", name="photo"):
        response = self.client.api_call(
            "chat.postMessage", timeout=15, channel=location, text=message,
            attachments=[{"text": name, "image_url": url}])
        if not response.get("ok"):
            raise RuntimeError("Slack rejected post: " + response.get("error", "unknown error"))
        return response
