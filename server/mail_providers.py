"""Provider configuration for read-only mailbox import."""
import os
from dataclasses import dataclass

import idna

if __package__:
    from .runtime_environment import environment
else:
    from runtime_environment import environment

PROVIDERS_ENV = "NIUMA_MAIL_IMPORT_PROVIDERS"


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    domains: tuple[str, ...]
    host: str
    always_enabled: bool
    help_url: str
    password_label: str = "客户端授权密码"
    port: int = 993


# NetEase publishes one authorization-code guide for 163, 126 and yeah.net.
NETEASE_AUTH_HELP = ("https://help.mail.163.com/faqDetail.do?code="
                     "d7a5dc8471cd0c0e8b4b8f4f8e49998b374173cfe9171305fa1ce630d7f67ac286624f309a1a7089")


PROVIDERS = (
    Provider("pku", "北大邮箱", ("pku.edu.cn",), "imap.pku.edu.cn", True,
             "https://its.pku.edu.cn/faq_mail_clientPass.jsp"),
    Provider("pku_stu", "北大学生邮箱", ("stu.pku.edu.cn",), "imaphz.qiye.163.com", True,
             "https://office.163.com/helpCenter/mail/search.html?query=%E5%AE%A2%E6%88%B7%E7%AB%AF%E9%85%8D%E7%BD%AE&pageNo=0"),
    Provider("qq", "QQ邮箱", ("qq.com",), "imap.qq.com", False,
             "https://service.mail.qq.com/detail/0/75", "授权码"),
    Provider("163", "网易163邮箱", ("163.com",), "imap.163.com", False,
             NETEASE_AUTH_HELP, "授权码"),
    Provider("126", "网易126邮箱", ("126.com",), "imap.126.com", False,
             NETEASE_AUTH_HELP, "授权码"),
    Provider("gmail", "Gmail", ("gmail.com",), "imap.gmail.com", False,
             "https://support.google.com/accounts/answer/185833?hl=zh-Hans", "应用专用密码"),
)


def enabled_providers():
    extra = os.environ.get(PROVIDERS_ENV)
    if extra is None and environment() == "development":
        return PROVIDERS
    ids = {part.strip() for part in (extra or "").split(",")}
    return tuple(p for p in PROVIDERS if p.always_enabled or p.id in ids)


def resolve_address(address, *, enabled_only=True):
    if not isinstance(address, str) or address.count("@") != 1:
        raise ValueError("invalid_request")
    local, domain = address.split("@")
    if not local or any(c.isspace() or not c.isprintable() for c in local):
        raise ValueError("invalid_request")
    try:
        domain = idna.encode(domain, uts46=True, std3_rules=True).decode("ascii").lower()
    except idna.IDNAError:
        raise ValueError("invalid_request") from None
    for provider in (enabled_providers() if enabled_only else PROVIDERS):
        if domain in provider.domains:
            return f"{local}@{domain}", provider
    raise ValueError("unsupported_domain")
