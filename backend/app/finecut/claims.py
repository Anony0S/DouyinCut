"""Local comparison of product assertions. Never forward the comparison to the reviewer."""
import re
import unicodedata
from itertools import groupby


_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_QUANTITY = re.compile(
    r"([零〇一二两三四五六七八九十百千\d]+(?:[.点]\d+)?)"
    r"(公斤|千克|斤|克|kg|g|厘米|公分|毫米|cm|mm|米|号|码|元|块钱?|%|折|毫升|ml)")
_UNITS = {"码": "号", "千克": "公斤", "kg": "公斤", "g": "克", "公分": "厘米", "cm": "厘米",
          "mm": "毫米", "ml": "毫升", "块": "元", "块钱": "元"}
# Explicit discounts need confirmation even if the amount is omitted. For bare
# numbers, require price language and keep measurements, counts and times distinct.
_DISCOUNT = re.compile(
    r"券后|用券|叠券|抵扣券|折后|减后价|降价|特价|一口价|秒杀价|半价|底价|抄底价"
    r"|立减|直减|再减|立省|直省|补贴价|限量价|专享价|折上折"
    r"|(?<!温度)(?<!气温)(?<!体感)直降(?![\d零一二两三四五六七八九十百.点]+(?:度|°))")
_AMOUNT = re.compile(r"(?:\d+|[零〇一二两三四五六七八九十百千万]+)(?:[.点][零〇一二两三四五六七八九\d]+)?")
_PRICE_BEFORE = re.compile(
    r"(?:价(?:格|钱)?|只要|只需|仅需|仅要|仅售|只售|仅卖|只卖|卖|实付|到手|拍下|拿下"
    r"|全场|直播间|现仅|一件|每件|一套|每套"
    r"|省下?|降至|降到|减至|减到|低到|只花|只付|不要|不用|只收|花费|就要|就卖|只用)"
    r"(?:是|为|仅|才|就|不到|大约|约|至|到)?[,:!~]*$")
_PRICE_AFTER = re.compile(r"[,!~]*(?:就能|即可|就可|就)?(?:到手|拿下|带走|带回家|包邮|入手|买到|拍下|起售|抢购|一件|一套)")
_NON_PRICE_UNIT = re.compile(
    r"公斤|千克|斤|克|kg|g|厘米|毫米|公分|米|cm|mm|号|码|岁|年|月|日|天|小时|分钟|分|秒|度|°"
    r"|镜|帧|步|件|套|次|个|款|种|条|色|层|张|双|遍|招|处|人|折叠|圈")
_PROMO = re.compile(
    r"优惠|促销|折扣|领券|抢券|特惠|低至|赠品|限时|满减|清仓|倒计时|到手价|秒杀|包邮|免单|半价"
    r"|赠|白送|附送|额外送|还送|就送|再送|免费|返现|福利价|活动价|第二件|[¥￥]\d"
    r"|(?:买|(?<!实)拍|购|下单|满|凑|付款|支付|入会|加购|领取|今天|今晚|全场|活动).{0,10}(?:送|赠|减|返|免|立省)"
    r"|(?:送|赠)[\d零一二两三四五六七八九十]|送礼品|送好礼")


def compact(text):
    return re.sub(r"[\s*]+", "", unicodedata.normalize("NFKC", text or "").lower())


def price_claim(text):
    text = compact(text)
    if _DISCOUNT.search(text):
        return True
    for match in _AMOUNT.finditer(text):
        after = text[match.end():]
        if _PRICE_AFTER.match(after):
            return True
        if match.group() == "一" and after.startswith(("下", "抬", "穿", "看", "拉")):
            continue
        if not _NON_PRICE_UNIT.match(after) and _PRICE_BEFORE.search(text[:match.start()]):
            return True
    return False


def number(value):
    value = value.translate(_DIGITS).replace("点", ".")
    if not re.search("[十百千]", value):
        return value
    total = 0
    for factor, scale in (("千", 1000), ("百", 100), ("十", 10)):
        if factor in value:
            head, value = value.split(factor, 1)
            if head and not head.isdecimal():
                return "?"
            total += int(head or 1) * scale
    return str(total + int(value or 0)) if not value or value.isdecimal() else "?"


def quantities(text):
    return {(_UNITS.get(unit, unit), number(value)) for value, unit in _QUANTITY.findall(compact(text))}


def promotional_claim(text):
    text = compact(text)
    return bool(price_claim(text) or _PROMO.search(text)
                or any(unit in {"元", "折", "%"} for unit, _ in quantities(text)))


def continuous_promotion(parts):
    """Check a single playback track. A missing segment ends the current run."""
    for present, run in groupby(parts, key=bool):
        if not present:
            continue
        pieces = [compact(part) for part in run]
        joined = "".join(pieces)
        if promotional_claim(joined):
            return True
        if len(pieces) == 1:
            continue
        # Also check without punctuation added by ASR at segment boundaries.
        # Keep the original check above so "99！款式丰富" never becomes "99款".
        seamless = "".join(part.strip("。！？!?，,、:；;…") for part in pieces)
        if seamless != joined and promotional_claim(seamless):
            return True
        # Keep the single-fragment guard too. A following shot may start a
        # different sentence, but a unit directly after a number belongs to it.
        offset = 0
        for piece in pieces:
            offset += len(piece)
            unit = _NON_PRICE_UNIT.match(joined, offset)
            if unit and re.search(r"[零〇一二两三四五六七八九十百千万\d]$", piece):
                piece += unit.group()
            if promotional_claim(piece):
                return True
    return False


def evidence_conflict(text, *, check_hearing=True):
    text = compact(text)
    return bool((check_hearing and re.search(r"无法.{0,4}听|未.{0,4}听|听不|无音轨|无声画面", text))
                or re.search(
                    r"尺码冲突|错款|换款|不同款|不一致|矛盾|冲突|待核|未核|无法确认"
                    r"|(?:手持|比搭|比裙).{0,8}(?:换装|已穿上|穿上)"
                    r"|(?:贴纸|贴片|角标|标签|尺码表).{0,16}(?:为准|覆盖|改成|改为)", text))


def risky_claim(text, *, check_hearing=True):
    return promotional_claim(text) or evidence_conflict(text, check_hearing=check_hearing)


def inconsistent(values, facts):
    """A stated condition cannot be replaced by a conflicting value of the same unit."""
    units = {unit for unit, _ in facts}
    return any(value == "?" or (unit in units and (unit, value) not in facts) for unit, value in values)
