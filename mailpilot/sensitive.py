"""用标题和寄件人判断验证码、密码、登录链接类邮件。不能用 LLM。宁可多挡。"""
import re
import unicodedata

_TEXT = re.compile(
    r"密码|密碼|验证码|驗證碼|校验码|校驗碼|确认码|確認碼|认证码|認證碼|授权码|授權碼|激活码|啟用碼"
    r"|动态码|動態碼|身份验证|身分驗證|双重验证|雙重驗證|两步验证|兩步驟驗證"
    r"|(登录|登入|登錄).{0,6}(链接|連結|鏈接|验证|驗證|代码|代碼)"
    r"|验证.{0,6}(邮箱|電郵|电邮|邮件|帐号|账号|帳號)|驗證.{0,6}(郵箱|電郵|郵件|帳號|信箱)"
    r"|password|passcode|passwort|\botp\b|\btac\b|\b2fa\b|\bmfa\b"
    r"|one[- ]?time|two[- ](factor|step)|2[- ]step|magic link"
    r"|(verification|security|access|login|log[- ]in|sign[- ]?in|confirmation|auth\w*) (code|link)"
    r"|(verify|confirm|activate) (your|you|this|the|email|e-mail|account|identity)"
    r"|\byour\b.{0,40}\bcode\b|\bcode\b.{0,20}\d{4,8}|\b\d{4,8}\b.{0,40}\bcode\b"
    r"|(account|password) recovery"
    # 马来文
    r"|kata ?laluan|kod (pengesahan|keselamatan|akses|pengaktifan|log masuk)|log masuk"
    r"|(sahkan|aktifkan) (akaun|e-?mel|identiti|alamat)|pengesahan (akaun|e-?mel|identiti)"
)
_SENDER = re.compile(r"otp|verif|account-?security|accountprotection|password")


def is_sensitive(subject: str, sender: str) -> bool:
    def normal(text: str) -> str:
        text = unicodedata.normalize("NFKC", text).casefold()
        return " ".join(text.replace("\u200b", "").split())

    return bool(_TEXT.search(normal(subject)) or _SENDER.search(normal(sender)))
