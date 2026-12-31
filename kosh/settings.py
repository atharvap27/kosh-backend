"""Everything that differs between the laptop, the tests and the online server. Names in .env start with KOSH_."""

from functools import lru_cache
from typing import Literal, Self
from uuid import UUID

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Passwords in local.env contain this. They are in Git, so they must never be used online.
LAPTOP_ONLY = "laptop-only"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KOSH_", extra="ignore")

    place: Literal["laptop", "online", "test"] = "laptop"
    # There is nothing but made-up data in the database. Real customers need this to be false.
    sample_data_only: bool = True

    database_url: SecretStr
    # Owns the tables. Only for migrations and backups, so the server itself does not need it.
    migrate_database_url: SecretStr | None = None
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    # Makes stored codes useless to anyone who copies the database.
    secret_key: SecretStr
    database_connections: int = 5

    # Web addresses that may open the live channel or send changes, with commas between them.
    allowed_origins: str = ""
    # Where browsers open the live channel, such as wss://kosh-api.onrender.com/api/live. Empty: the apps' own address.
    live_url: str = ""
    # The address in table QR codes. Empty: the address where the Back office is open.
    public_url: str = ""
    # Vercel sends this with every request, so we can believe what it says about the visitor's address.
    proxy_secret: SecretStr | None = None

    messages: Literal["console", "meta"] = "console"
    meta_token: SecretStr | None = None
    meta_phone_number_id: str = ""
    meta_code_template: str = ""
    meta_language: str = "en"

    # Razorpay's test keys for the sample restaurant. Others connect their own account in the Back office. Without one,
    # the QR code goes to the outlet's own UPI ID and staff mark payments by hand.
    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None
    # Restaurants may also connect live keys of their own account while this server is otherwise for trying out. Then real money moves.
    live_payments: bool = False
    # A stand-in that never moves money. Only for tests and for trying things on the laptop.
    simulated_payments: bool = False

    # Where photos are kept: in a folder on the laptop, in a private bucket of Supabase Storage online.
    files_folder: str = ""
    supabase_url: str = ""
    supabase_secret_key: SecretStr | None = None

    # Google's Gemini reads menus, answers questions and writes posts. Without a key, only these parts are missing.
    gemini_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    # Thinks about a restaurant once a day. Google gives only a few free answers a day of it; after those, the model above does it.
    gemini_thinker: str = "gemini-3.8-flash"
    # What one restaurant may use in a month, at Google's price for paying customers. The free key costs nothing.
    ai_dollars_a_month: int = 5
    # A stand-in with fixed answers. Only for tests and for trying things on the laptop.
    simulated_ai: bool = False

    # Cloudflare makes photos of dishes and posters: its Workers AI has free ones each day. Without a token, people add their own.
    cloudflare_account_id: str = ""
    cloudflare_token: SecretStr | None = None
    # So many for one restaurant.
    pictures_a_month: int = 50

    # Kosh's own app at Meta, so that restaurants can connect their Instagram account. Without it, they download posters.
    instagram_app_id: str = ""
    instagram_app_secret: SecretStr | None = None
    # A stand-in that posts nothing. Only for tests and for trying things on the laptop.
    simulated_instagram: bool = False

    # The demo outlet: it uses the test keys above, and has the pickup page without a name in the address.
    pickup_outlet: UUID = UUID("3266a22d-942e-517f-a66f-b41f68875703")

    # Signs in to the demo restaurant. Use your own number to get its codes on WhatsApp.
    demo_owner_mobile: str = "9822000101"

    @model_validator(mode="after")
    def _is_safe(self) -> Self:
        if self.place == "online":
            urls = (self.database_url, self.migrate_database_url, self.secret_key)
            if any(value and LAPTOP_ONLY in value.get_secret_value() for value in urls):
                raise ValueError("A password from local.env must not be used online")
            if not self.allowed_origins:
                raise ValueError("KOSH_ALLOWED_ORIGINS is missing")
        if self.messages == "console" and self.place == "online" and not self.sample_data_only:
            raise ValueError("KOSH_MESSAGES=console writes sign-in codes to the log. That is only for sample data")
        if self.messages == "meta" and not (self.meta_token and self.meta_phone_number_id and self.meta_code_template):
            raise ValueError("KOSH_MESSAGES=meta also needs KOSH_META_TOKEN, _PHONE_NUMBER_ID and _CODE_TEMPLATE")
        if self.razorpay_key_id and not self.razorpay_key_id.startswith("rzp_test_"):
            raise ValueError(
                "KOSH_RAZORPAY_KEY_ID must be a test key: it starts with rzp_test_. Owners connect live keys in the Back office"
            )
        if self.razorpay_key_id and not self.razorpay_key_secret:
            raise ValueError("KOSH_RAZORPAY_KEY_SECRET is missing")
        if self.simulated_payments and self.place == "online":
            raise ValueError("KOSH_SIMULATED_PAYMENTS says that money came when nobody paid. It is only for the laptop")
        if self.gemini_key and not self.sample_data_only:
            raise ValueError(
                "KOSH_GEMINI_KEY is a free key, and Google may read what goes to it. That is only for sample data"
            )
        if self.cloudflare_token and not self.cloudflare_account_id:
            raise ValueError("KOSH_CLOUDFLARE_ACCOUNT_ID is missing")
        if self.simulated_ai and self.place == "online":
            raise ValueError("KOSH_SIMULATED_AI gives made-up answers. It is only for the laptop")
        if self.instagram_app_id and not self.instagram_app_secret:
            raise ValueError("KOSH_INSTAGRAM_APP_SECRET is missing")
        if self.instagram_app_id and not self.web_address.startswith("https://"):
            raise ValueError("Instagram loads posters from our address, so KOSH_PUBLIC_URL must start with https://")
        if self.simulated_instagram and self.place == "online":
            raise ValueError("KOSH_SIMULATED_INSTAGRAM posts nothing. It is only for the laptop")
        if self.supabase_secret_key and not self.supabase_url.startswith("https://"):
            raise ValueError("KOSH_SUPABASE_URL is missing. It looks like https://abcdefgh.supabase.co")
        if self.files_folder and self.place == "online":
            raise ValueError(
                "KOSH_FILES_FOLDER is only for the laptop. Online, files in a folder are lost at each deploy"
            )
        return self

    @property
    def files(self) -> Literal["supabase", "folder", "none"]:
        return "supabase" if self.supabase_secret_key else "folder" if self.files_folder else "none"

    @property
    def payments(self) -> Literal["razorpay", "simulated", "none"]:
        return "razorpay" if self.razorpay_key_id else "simulated" if self.simulated_payments else "none"

    @property
    def ai(self) -> Literal["gemini", "simulated", "none"]:
        return "gemini" if self.gemini_key else "simulated" if self.simulated_ai else "none"

    @property
    def pictures(self) -> Literal["cloudflare", "simulated", "none"]:
        return "cloudflare" if self.cloudflare_token else "simulated" if self.simulated_ai else "none"

    @property
    def instagram(self) -> Literal["meta", "simulated", "none"]:
        return "meta" if self.instagram_app_id else "simulated" if self.simulated_instagram else "none"

    @property
    def web_address(self) -> str:
        """Where the apps are, for others who send people or programs there."""
        return self.public_url.rstrip("/") or next(iter(self.origins), "")

    @property
    def origins(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
