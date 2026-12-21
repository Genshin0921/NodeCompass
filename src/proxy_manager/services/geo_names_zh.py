"""Offline display names for geographic entries without a Chinese label."""
import re
import unicodedata

from proxy_manager.services.geo_us_city_names import US_CITY_NAMES
from proxy_manager.services.geo_us_city_names_user import USER_US_CITY_NAMES


_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]")

REGION_NAMES = {
    ("US", "alabama"): "阿拉巴马州",
    ("US", "alaska"): "阿拉斯加州",
    ("US", "arkansas"): "阿肯色州",
    ("US", "colorado"): "科罗拉多州",
    ("US", "connecticut"): "康涅狄格州",
    ("US", "delaware"): "特拉华州",
    ("US", "florida"): "佛罗里达州",
    ("US", "georgia"): "佐治亚州",
    ("US", "hawaii"): "夏威夷州",
    ("US", "idaho"): "爱达荷州",
    ("US", "illinois"): "伊利诺伊州",
    ("US", "indiana"): "印第安纳州",
    ("US", "iowa"): "艾奥瓦州",
    ("US", "kentucky"): "肯塔基州",
    ("US", "louisiana"): "路易斯安那州",
    ("US", "maine"): "缅因州",
    ("US", "maryland"): "马里兰州",
    ("US", "michigan"): "密歇根州",
    ("US", "minnesota"): "明尼苏达州",
    ("US", "mississippi"): "密西西比州",
    ("US", "missouri"): "密苏里州",
    ("US", "montana"): "蒙大拿州",
    ("US", "nebraska"): "内布拉斯加州",
    ("US", "nevada"): "内华达州",
    ("US", "new hampshire"): "新罕布什尔州",
    ("US", "new jersey"): "新泽西州",
    ("US", "new mexico"): "新墨西哥州",
    ("US", "new york"): "纽约州",
    ("US", "north dakota"): "北达科他州",
    ("US", "ohio"): "俄亥俄州",
    ("US", "oklahoma"): "俄克拉何马州",
    ("US", "oregon"): "俄勒冈州",
    ("US", "pennsylvania"): "宾夕法尼亚州",
    ("US", "rhode island"): "罗得岛州",
    ("US", "south carolina"): "南卡罗来纳州",
    ("US", "south dakota"): "南达科他州",
    ("US", "tennessee"): "田纳西州",
    ("US", "texas"): "德克萨斯州",
    ("US", "utah"): "犹他州",
    ("US", "vermont"): "佛蒙特州",
    ("US", "west virginia"): "西弗吉尼亚州",
    ("US", "wisconsin"): "威斯康星州",
    ("US", "wyoming"): "怀俄明州",
    ("GB", "england"): "英格兰",
}

CITY_NAMES = {
    ("GB", "london"): "伦敦",
}


_NAMES = {
    "ashburn": "阿什本",
    "virginia": "弗吉尼亚州",
    "amsterdam": "阿姆斯特丹",
    "arizona": "亚利桑那州",
    "california": "加利福尼亚州",
    "district of columbia": "哥伦比亚特区",
    "fairfield": "费尔菲尔德",
    "greensboro": "格林斯伯勒",
    "kansas": "堪萨斯州",
    "los angeles": "洛杉矶",
    "massachusetts": "马萨诸塞州",
    "mesa": "梅萨",
    "mountain view": "山景城",
    "new south wales": "新南威尔士州",
    "new york": "纽约",
    "new york city": "纽约市",
    "north carolina": "北卡罗来纳州",
    "north holland": "北荷兰省",
    "overland park": "欧弗兰帕克",
    "redmond": "雷德蒙德",
    "sao paulo": "圣保罗",
    "seattle": "西雅图",
    "springfield": "斯普林菲尔德",
    "sydney": "悉尼",
    "washington": "华盛顿州",
    "washington d.c.": "华盛顿",
    "washington dc": "华盛顿",
    "quebec": "魁北克省",
    "montreal": "蒙特利尔",
    "san francisco": "旧金山",
}

_AREAS = {
    "college oaks": "学院橡树区",
    "downtown": "市中心",
    "kleinman park neighborhood": "克莱曼公园社区",
    "queen anne": "安妮女王区",
    "south beach": "南海滩",
}


def has_han(text):
    return bool(_HAN.search(text))


def _key(text):
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def us_city_name(region, city):
    state, name = _key(region), _key(city)
    return US_CITY_NAMES.get(state, {}).get(name) or USER_US_CITY_NAMES.get(state, {}).get(name, "")


def localized_name(section, missing_translation):
    """Prefer existing Chinese labels and preserve the placeholder when absent."""
    names = section.get("names") if isinstance(section, dict) else None
    if not isinstance(names, dict):
        return ""
    values = {key.casefold().replace("_", "-"): value.strip() for key, value in names.items()
              if isinstance(key, str) and isinstance(value, str) and 0 < len(value.strip()) <= 256
              and value.strip().isprintable()}
    for key in ("zh-cn", "zh-hans-cn", "zh-hans", "zh", "zh-tw", "zh-hk", "zh-hant",
                *(key for key in values if key.startswith("zh-"))):
        value = values.get(key, "")
        if has_han(value):
            return value
    for value in (values.get("en", ""), *values.values()):
        key = _key(value)
        if key in _NAMES:
            return _NAMES[key]
        parenthetical = re.fullmatch(r"(.+?)\s+\(([^()]+)\)", key)
        if parenthetical and parenthetical[1] in _NAMES:
            base = _NAMES[parenthetical[1]]
            area = _AREAS.get(parenthetical[2])
            return f"{base}（{area}）" if area else base
    return missing_translation if values else ""
