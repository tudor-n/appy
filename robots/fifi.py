"""fifi, the desk robot. Her head (the ESP32-S3 display) will serve the same /appy API as Dummy
(fifi repo: docs/APPY_LINK.md). Until FIFI_URL is set, she isn't online and says so."""
import os

from robots.link import RobotLink

OFFLINE = "fifi isn't online yet (her head with the Wi-Fi isn't built)"


class Fifi:
    name = "fifi"

    def __init__(self, link: RobotLink | None):
        self.link = link

    @classmethod
    def from_env(cls, env=os.environ) -> "Fifi":
        url = env.get("FIFI_URL", "").strip()
        return cls(RobotLink("fifi", url) if url else None)

    @property
    def online(self) -> bool:
        return self.link is not None

    def state(self) -> dict:
        return self.link.state() if self.link else {"error": OFFLINE}

    def say(self, text: str, need_wake: bool = False, follow_up: bool = False) -> dict:
        if self.link is None:
            return {"error": OFFLINE}
        return self.link.say(text, need_wake=need_wake, follow_up=follow_up)

    def stop(self) -> dict:
        return self.link.stop() if self.link else {"error": OFFLINE}
