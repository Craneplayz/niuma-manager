"""Provider configuration for read-only mailbox import."""
from dataclasses import dataclass

import idna


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    domains: tuple[str, ...]
    host: str
    enabled: bool
    help_url: str
    password_label: str = "客户端授权密码"
    port: int = 993


PROVIDERS = (
    Provider("pku", "北大邮箱", ("pku.edu.cn",), "imap.pku.edu.cn", True,
             "https://its.pku.edu.cn/faq_mail_clientPass.jsp"),
    Provider("pku_stu", "北大学生邮箱", ("stu.pku.edu.cn",), "imaphz.qiye.163.com", True,
             "https://office.163.com/helpCenter/mail/search.html?query=%E5%AE%A2%E6%88%B7%E7%AB%AF%E9%85%8D%E7%BD%AE&pageNo=0"),
    Provider("qq", "QQ邮箱", ("qq.com",), "imap.qq.com", False,
             "https://service.mail.qq.com/detail/0/75", "授权码"),
    Provider("163", "网易163邮箱", ("163.com",), "imap.163.com", False,
             "https://help.mail.163.com/faq.do?m=list&categoryID=160", "授权码"),
    Provider("126", "网易126邮箱", ("126.com",), "imap.126.com", False,
             "https://help.mail.126.com/faq.do?m=list&categoryID=160", "授权码"),
)


def resolve_address(address):
    if not isinstance(address, str) or address.count("@") != 1:
        raise ValueError("invalid_request")
    local, domain = address.split("@")
    if not local or any(c.isspace() or not c.isprintable() for c in local):
        raise ValueError("invalid_request")
    try:
        domain = idna.encode(domain, uts46=True, std3_rules=True).decode("ascii").lower()
    except idna.IDNAError:
        raise ValueError("invalid_request") from None
    for provider in PROVIDERS:
        if provider.enabled and domain in provider.domains:
            return f"{local}@{domain}", provider
    raise ValueError("unsupported_domain")
