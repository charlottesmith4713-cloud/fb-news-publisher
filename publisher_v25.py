# -*- coding: utf-8 -*-
"""
نظام نشر الأخبار المستمر - النسخة 25 (GitHub Actions Ready)
================================================================
✨ الجديد في v25:

🆕 ميزات جديدة:
  ✅ وضع --once: دورة واحدة ثم خروج (مثالي لـ GitHub Actions)
  ✅ وضع --max-posts N: حد أقصى للمنشورات في كل تشغيل
  ✅ وضع --verify-sources: فحص المصادر فقط بدون نشر
  ✅ 7 مصادر إخبارية عراقية جديدة (المجموع: 15 مصدر)
  ✅ خطوط إضافية للتوافق مع GitHub Actions runners

🔗 المصادر الجديدة:
  ✅ نون نيوز (non14)        - non14.net
  ✅ كتابات                  - kitabat.com
  ✅ شبكة أخبار العراق        - aliraqnews.com
  ✅ المسلة                  - almasalah.com
  ✅ صوت العراق              - sotaliraq.com
  ✅ Iraq Business News      - iraq-businessnews.com
  ✅ INA رابط احتياطي         - ina.iq/rss_feed.xml

💎 تذكير بمميزات v24 المُحفاظ عليها:
  ✅ python-bidi (عرض عربي صحيح)
  ✅ retry counter (لا فقدان أخبار)
  ✅ جلب متوازي (15 مصدر بالتوازي)
  ✅ font cache (تسريع توليد الصور)
  ✅ fast gradient (Image.linear_gradient)
  ✅ JPEG output (حجم أقل بـ 70%)
  ✅ logging مع مستويات
  ✅ معالجة SIGTERM/SIGINT
  ✅ hash-based dedup
  ✅ urljoin للروابط النسبية

📁 ملف DB: news_cache.db بجانب السكربت (قابل للتعديل عبر NEWS_DB_PATH)

🚀 طرق التشغيل:
  python publisher_v25.py                    # حلقة لا نهائية (VPS/PythonAnywhere)
  python publisher_v25.py --once             # دورة واحدة (GitHub Actions)
  python publisher_v25.py --once --max-posts 5  # حد أقصى 5 منشورات
  python publisher_v25.py --verify-sources   # فحص المصادر فقط
"""

import os
import sys
import io
import re
import time
import signal
import hashlib
import sqlite3
import logging
import argparse
import traceback
import asyncio
import shutil
import subprocess
import tempfile
import json
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Optional, Dict, List, Tuple
from urllib.parse import urljoin, urlparse


# =====================================================
# إعداد Logging أولاً (قبل أي شيء آخر)
# =====================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S',
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger('publisher')

# قمع رسائل المكتبات الخارجية المزعجة
logging.getLogger('urllib3').setLevel(logging.WARNING)
logging.getLogger('PIL').setLevel(logging.WARNING)
logging.getLogger('requests').setLevel(logging.WARNING)


# =====================================================
# استيراد المكتبات الخارجية مع معالجة fallback
# =====================================================
try:
    import requests
    import feedparser
    from bs4 import BeautifulSoup
    from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageEnhance
except ImportError as e:
    logger.error(f"❌ مكتبة أساسية مفقودة: {e}")
    logger.error("   شغّل: pip install -r requirements.txt")
    sys.exit(1)

# معالجة النص العربي - الإضافة الحرجة في v24
try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    _HAS_RTL = True
except ImportError as e:
    logger.warning(f"⚠️ مكتبات RTL مفقودة: {e}")
    logger.warning("   النص العربي قد يظهر معكوساً على الصور!")
    logger.warning("   شغّل: pip install arabic-reshaper python-bidi")
    _HAS_RTL = False


try:
    from PIL import features as _pil_features
    _HAS_RAQM = _pil_features.check('raqm')
except Exception:
    _HAS_RAQM = False


def ar(text: Optional[str]) -> str:
    """تحويل النص العربي للعرض الصحيح.

    v26 النهائي - استراتيجية ذكية:
    - إذا libraqm متاح: نمرر النص خاماً (Pillow يعالج shaping + bidi تلقائياً)
    - إذا libraqm غير متاح لكن RTL متاح: نطبق reshape + bidi يدوياً
    - في الحالات الأخرى: نمرر النص خاماً (آخر حل)

    هذه الاستراتيجية تضمن العمل في كل البيئات.
    """
    if not text:
        return ""

    # الأفضلية الأولى: libraqm (يعالج العربية تلقائياً)
    if _HAS_RAQM:
        return str(text)

    # الأفضلية الثانية: reshape + bidi يدوي
    if _HAS_RTL:
        try:
            reshaped = arabic_reshaper.reshape(str(text))
            return get_display(reshaped)
        except Exception as e:
            logger.debug(f"خطأ في معالجة النص العربي: {e}")

    # آخر حل: النص الخام
    return str(text)


# =====================================================
# Cache للخطوط (تحسين أداء كبير)
# =====================================================
FONT_PATHS: Tuple[str, ...] = (
    # ============================================
    # v26 الإصدار النهائي: Noto Sans Arabic أولاً
    # لأنه يدعم العربية + الإنجليزية + الأرقام + الرموز
    # في نفس الخط (لا مربعات للأحرف الإنجليزية)
    # ============================================
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabicUI-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    # Amiri خط جميل لكن لا يدعم اللاتينية بالكامل
    "/usr/share/fonts/opentype/fonts-hosny-amiri/Amiri-Bold.ttf",
    "/usr/share/fonts/truetype/amiri/Amiri-Bold.ttf",
    # احتياطي
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

_font_cache: Dict[int, ImageFont.ImageFont] = {}
_resolved_font_path: Optional[str] = None
_font_path_searched: bool = False


def _resolve_font_path() -> Optional[str]:
    """البحث عن أول خط متاح (مرة واحدة فقط طول العمر)."""
    global _resolved_font_path, _font_path_searched
    if _font_path_searched:
        return _resolved_font_path
    _font_path_searched = True
    for path in FONT_PATHS:
        if os.path.exists(path):
            _resolved_font_path = path
            logger.info(f"📝 الخط المستخدم: {path}")
            return path
    logger.warning("⚠️ لم يُعثر على خط عربي، الخط الافتراضي قد لا يدعم العربية")
    return None


def get_font(size: int) -> ImageFont.ImageFont:
    """جلب خط بحجم محدد مع cache.

    v26: يستخدم النظام الحديث في Pillow اللي يدعم fallback fonts،
    بحيث الحروف اللي ما يدعمها الخط الأساسي تُرسم من خط احتياطي.
    """
    if size in _font_cache:
        return _font_cache[size]

    path = _resolve_font_path()
    try:
        if path:
            font = ImageFont.truetype(path, size)
        else:
            font = ImageFont.load_default()
    except (OSError, IOError) as e:
        logger.warning(f"خطأ في تحميل الخط بحجم {size}: {e}")
        font = ImageFont.load_default()

    _font_cache[size] = font
    return font


def _clean_text_for_font(text: str) -> str:
    """تنظيف النص من الأحرف اللاتينية التي قد تظهر كمربعات.

    v26: نستبدل الأحرف الإنجليزية بمكافئها العربي أو نزيلها
    من العنوان فقط (الكابشن يبقى كما هو).
    """
    if not text:
        return ""
    # استبدالات شائعة في الأخبار العراقية
    replacements = {
        '"': '"',  # علامة تنصيص يسرى
        '"': '"',  # علامة تنصيص يمنى
        ''': "'",
        ''': "'",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


# =====================================================
# قراءة متغيرات البيئة (مرة واحدة عند الـ import)
# =====================================================
def _load_token(env_name: str) -> str:
    """قراءة توكن الصفحة من متغير البيئة.

    يدعم صيغتين للتوافق مع v23:
    - 'page_id|token' (الصيغة القديمة المُركّبة)
    - 'token' (الصيغة الجديدة المباشرة - أبسط)
    """
    val = os.environ.get(env_name, '').strip()
    if not val:
        return ''
    if '|' in val:
        parts = val.split('|', 1)
        return parts[1].strip() if len(parts) > 1 else ''
    return val


# =====================================================
# الأرقام والشهور العربية (للتاريخ في التصميم)
# =====================================================
ARABIC_NUMERALS = str.maketrans('0123456789', '٠١٢٣٤٥٦٧٨٩')
ARABIC_MONTHS = {
    1: 'يناير', 2: 'فبراير', 3: 'مارس', 4: 'أبريل',
    5: 'مايو', 6: 'يونيو', 7: 'يوليو', 8: 'أغسطس',
    9: 'سبتمبر', 10: 'أكتوبر', 11: 'نوفمبر', 12: 'ديسمبر',
}


def format_arabic_date(dt: Optional[datetime] = None) -> str:
    """تنسيق التاريخ بالعربي. مثال: ١٦ يونيو ٢٠٢٦"""
    if dt is None:
        dt = datetime.now()
    day = str(dt.day).translate(ARABIC_NUMERALS)
    month = ARABIC_MONTHS.get(dt.month, '')
    year = str(dt.year).translate(ARABIC_NUMERALS)
    return f"{day} {month} {year}"


# =====================================================
# إعدادات الصفحات (ألوان احترافية + شعار لكل صفحة)
# =====================================================
PAGES_CONFIG: Dict[str, Dict] = {
    'salssal': {
        'page_id': '1104346172760947',
        'name': 'صلصال',
        'logo_letter': 'ص',
        'token': _load_token('PAGE_SALSSAL'),
        'bar_grad_start': (210, 175, 100),
        'bar_grad_end':   (140, 100,  45),
        'bar_text':       (255, 255, 255),
        'border1':        (220, 185, 110),
        'border2':        (160, 120,  55),
        'glow':           (255, 240, 180),
        'overlay_color':  ( 20,  10,   0),
        'deco_color':     (255, 220, 120),
        'accent':         (200,  50,  50),
    },
    'chai': {
        'page_id': '1078693568663658',
        'name': 'چاي سادة',
        'logo_letter': 'چ',
        'token': _load_token('PAGE_CHAI'),
        'bar_grad_start': ( 35,  22,   8),
        'bar_grad_end':   ( 15,   8,   2),
        'bar_text':       (212, 175,  55),
        'border1':        (212, 175,  55),
        'border2':        (140, 105,  25),
        'glow':           (255, 215,  80),
        'overlay_color':  ( 10,   5,   0),
        'deco_color':     (212, 175,  55),
        'accent':         (220,  40,  40),
    },
    'taboga': {
        'page_id': '1063874040148711',
        'name': 'طابوگة',
        'logo_letter': 'ط',
        'token': _load_token('PAGE_TABOGA'),
        'bar_grad_start': (  5,   5,   5),
        'bar_grad_end':   (  0,   0,   0),
        'bar_text':       (212, 175,  55),
        'border1':        (212, 175,  55),
        'border2':        (140, 105,  25),
        'glow':           (255, 215,  80),
        'overlay_color':  (  0,   0,   0),
        'deco_color':     (212, 175,  55),
        'accent':         (220,  40,  40),
    },
    'tein': {
        'page_id': '1094102397116855',
        'name': 'طين',
        'logo_letter': 'ط',
        'token': _load_token('PAGE_TEIN'),
        'bar_grad_start': (230, 215, 185),
        'bar_grad_end':   (200, 180, 145),
        'bar_text':       ( 90,  55,  20),
        'border1':        (180, 145,  90),
        'border2':        (120,  90,  45),
        'glow':           (200, 160,  80),
        'overlay_color':  ( 60,  35,  10),
        'deco_color':     (150, 110,  55),
        'accent':         (180,  40,  40),
    },
}

# =====================================================
# Postiz (اختياري): النشر عبر Postiz بدل Graph API مباشرة
# =====================================================
# فعّله بمفتاح POSTIZ_API_KEY ومعرّف قناة فيسبوك في Postiz لكل صفحة:
#   POSTIZ_SALSSAL, POSTIZ_CHAI, POSTIZ_TABOGA, POSTIZ_TEIN
# (المعرّف من: postiz integrations:list). الصفحة بلا معرّف تبقى على Graph API.
# الريلز تبقى على Graph API وتحتاج توكن الصفحة.
POSTIZ_API_KEY = os.environ.get('POSTIZ_API_KEY', '').strip()
POSTIZ_API_URL = (os.environ.get('POSTIZ_API_URL', '').strip()
                  or 'https://api.postiz.com').rstrip('/')
for _key, _cfg in PAGES_CONFIG.items():
    _cfg['postiz_id'] = os.environ.get(f'POSTIZ_{_key.upper()}', '').strip()


def uses_postiz(p: Dict) -> bool:
    return bool(POSTIZ_API_KEY and p.get('postiz_id'))


def page_enabled(p: Dict) -> bool:
    return bool(p.get('token')) or uses_postiz(p)


# =====================================================
# مصادر الأخبار والكلمات المفتاحية
# =====================================================
IRAQI_SOURCES: Tuple[str, ...] = (
    # ============================================
    # المصادر العراقية الرئيسية (18 مصدر)
    # ============================================
    'https://www.alsumaria.tv/Rss/iraq-latest-news/ar',  # السومرية - أخبار العراق
    'https://www.rudaw.net/arabic/rss',            # رووداو
    'https://www.ina.iq/rss.xml',                  # INA - وكالة الأنباء العراقية
    'https://kitabat.com/feed/',                   # كتابات
    'https://aliraqnews.com/feed/',                # شبكة أخبار العراق
    'https://almasalah.com/rss/',                  # المسلة
    'https://www.sotaliraq.com/feed/',             # صوت العراق
    'https://www.iraq-businessnews.com/feed/',     # Iraq Business News
    'https://www.iraqakhbar.com/feed/',            # أخبار العراق
    'https://iraqpaper.com/feed/',                 # جريدة العراق الإخبارية
    'https://www.al-furatnews.com/feed/',          # الفرات نيوز
    'https://ultrairaq.ultrasawt.com/rss.xml',     # ألترا عراق
    'https://www.alsabaah.iq/rss.xml',             # جريدة الصباح
    'https://baghdadtoday.news/rss.xml',           # بغداد اليوم
    'https://www.alaalem.com/feed/',               # العالم الجديد
    'https://almadapaper.net/feed/',               # المدى
    # منصات تيليغرام العامة (t.me/s/...)
    'tg:media964',                                 # 964
    'tg:Utviraq',                                  # UTV
    'tg:baghdadtoday',                             # بغداد اليوم
    'tg:rudawarabic',                              # رووداو عربية
)

# المصادر الإقليمية: يُشترط ذكر العراق في العنوان نفسه (وليس الملخص فقط)
# حتى لا تُنشر أخبار دول أخرى ذُكر فيها العراق عَرَضاً
REGIONAL_SOURCES: Tuple[str, ...] = (
    'https://www.aljazeera.net/aljazeerarss/a7c186be-1baa-4bd4-9d80-a84db769f779/73d0e1b4-532f-45ef-b135-bfdff8b8cab9',  # الجزيرة
    'https://feeds.bbci.co.uk/arabic/rss.xml',                          # BBC العربية
    'https://arabic.rt.com/rss/',                                       # RT العربية
    'https://www.alarabiya.net/.mrss/ar.xml',                           # العربية (الحدث)
    'https://www.alarabiya.net/.mrss/ar/aswaq.xml',                     # العربية - أسواق
    'https://www.alarabiya.net/.mrss/ar/arab-and-world/iraq.xml',       # العربية - العراق
    'https://www.skynewsarabia.com/rss',                                # سكاي نيوز عربية
    'https://www.france24.com/ar/rss',                                  # France 24 عربي
    'https://rss.dw.com/rdf/rss-ar-all',                                # DW عربي
    'https://arabic.cnn.com/api/v1/rss/middle-east/rss.xml',            # CNN عربي - الشرق الأوسط
    'https://arabic.cnn.com/api/v1/rss/world/rss.xml',                  # CNN عربي - العالم
    'https://aawsat.com/feed',                                          # الشرق الأوسط
    'https://24.ae/feed',                                               # 24 الإماراتية
    'https://www.annahar.com/rss',                                      # النهار
    'https://www.aa.com.tr/ar/rss/default?cat=guncel',                  # الأناضول
    'https://www.alquds.co.uk/feed/',                                   # القدس العربي
    'https://www.ultrasawt.com/rss.xml',                                # ألترا صوت
)

NEWS_SOURCES: Tuple[str, ...] = IRAQI_SOURCES + REGIONAL_SOURCES

IRAQ_KEYWORDS: Tuple[str, ...] = (
    'العراق', 'عراق', 'بغداد', 'البصرة', 'الموصل', 'أربيل', 'كركوك',
    'السليمانية', 'النجف', 'كربلاء', 'الكاظمي', 'شياع السوداني', 'الزيدي', 'الحكومة العراقية',
    'البرلمان العراقي', 'الجيش العراقي', 'الحشد الشعبي', 'الكرد', 'العراقي',
    'العراقية', 'العراقيين', 'دينار', 'نفط العراق',
    'واسط', 'الكوت', 'ديالى', 'بعقوبة', 'الأنبار', 'الرمادي', 'الفلوجة', 'ذي قار', 'الناصرية',
    'ميسان', 'العمارة', 'الديوانية', 'القادسية', 'المثنى', 'السماوة', 'بابل', 'الحلة',
    'صلاح الدين', 'تكريت', 'سامراء', 'نينوى', 'دهوك', 'حلبجة', 'كردستان', 'كوردستان',
    'مجلس الوزراء', 'مجلس النواب', 'الإطار التنسيقي', 'هيئة النزاهة', 'الرافدين', 'البنك المركزي العراقي',
)


# =====================================================
# Headers موحدة (User-Agent كامل وحديث)
# =====================================================
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)
REQUEST_HEADERS = {'User-Agent': USER_AGENT}
IMAGE_HEADERS = {
    'User-Agent': USER_AGENT,
    'Accept': 'image/webp,image/apng,image/*,*/*;q=0.8',
    'Referer': 'https://www.google.com/',
}


# =====================================================
# الإعدادات العامة
# =====================================================
def _env_int(name: str, default: int) -> int:
    """قراءة رقم صحيح من متغير بيئة مع قيمة افتراضية."""
    try:
        return int(os.environ.get(name, '').strip() or default)
    except ValueError:
        return default


# قاعدة البيانات بجانب السكربت (لا تُمسح مع /tmp عند إعادة التشغيل)
DB_PATH = os.environ.get(
    'NEWS_DB_PATH',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'news_cache.db'),
)
# إصدار Facebook Graph API (v18.0 القديم أُوقف - قابل للتعديل عبر FB_GRAPH_VERSION)
FB_GRAPH_VERSION = os.environ.get('FB_GRAPH_VERSION', 'v23.0').strip()
# أقل فترة بين منشورين في الحلقة المستمرة (افتراضي 5 دقائق) لتجنب تقييد فيسبوك
MIN_POST_INTERVAL_SECONDS = _env_int('MIN_POST_INTERVAL_SECONDS', 300)
# الانتظار بين المنشورات داخل دورة --once
ONCE_POST_GAP_SECONDS = _env_int('ONCE_POST_GAP_SECONDS', 30)
# distribute: كل صفحة تأخذ خبراً مختلفاً (افتراضي) | same: نفس الخبر على كل الصفحات
POST_MODE = os.environ.get('POST_MODE', 'distribute').strip().lower()
SUMMARY_MAX_CHARS = 220               # أقصى طول للملخص في نص المنشور

# ===== إعادة الصياغة بالذكاء الاصطناعي (Claude) - اختيارية =====
# مع سر ANTHROPIC_API_KEY: كل خبر يُعاد صياغته بأسلوب الصفحة (محتوى أصلي)،
# ونص الريل يُكتب باللهجة البغدادية، ويُفحص الخبر ضد سياسات الربح.
AI_MODEL = os.environ.get('AI_MODEL', 'claude-opus-5-5').strip()
AI_EFFORT = os.environ.get('AI_EFFORT', 'medium').strip()
# مزوّد مجاني: GitHub Models عبر GITHUB_TOKEN الخاص بـ Actions (بلا مفتاح ولا دفع).
# Claude يُستخدم فقط إذا أُضيف سر ANTHROPIC_API_KEY (اختياري ومدفوع).
GH_MODELS_TOKEN = os.environ.get('GH_MODELS_TOKEN', '').strip()
GH_MODEL = os.environ.get('GH_MODEL', 'openai/gpt-4.1-mini').strip()
GH_MODELS_DAILY_LIMIT = _env_int('GH_MODELS_DAILY_LIMIT', 140)   # الحد المجاني ~150 طلب/يوم
AI_PROVIDER = ('claude' if os.environ.get('ANTHROPIC_API_KEY', '').strip()
               else 'github' if GH_MODELS_TOKEN else '')
AI_ENABLED = bool(AI_PROVIDER) and \
    os.environ.get('AI_REWRITE', '1').strip() not in ('0', 'false', 'no')
# نص الشارة على الصور: "خبر عاجل" على كل منشور يُعد تضليلاً/إثارة حسب سياسات الربح
BADGE_TEXT = os.environ.get('BADGE_TEXT', 'أخبار العراق').strip() or 'أخبار العراق'

# ===== الريلز (فيديو عمودي بصوت يقرأ العنوان) =====
REELS_ENABLED = os.environ.get('REELS_ENABLED', '1').strip() not in ('0', 'false', 'no', '')
# فيسبوك يسمح بـ 30 ريل عبر الـ API لكل صفحة خلال 24 ساعة متحركة:
# 29 ريل يومياً موزعة بالتساوي = ريل لكل صفحة كل 50 دقيقة (أقصى استمرارية بلا رفض)
REEL_INTERVAL_MINUTES = _env_int('REEL_INTERVAL_MINUTES', 50)
REEL_DAILY_LIMIT = _env_int('REEL_DAILY_LIMIT', 29)
REEL_VOICE = os.environ.get('REEL_VOICE', 'ar-IQ-BasselNeural').strip()  # صوت عراقي (Microsoft Edge TTS)
# نبرة حماسية وعاجلة: أسرع قليلاً، أعلى طبقة، وصوت أقوى
REEL_VOICE_RATE = os.environ.get('REEL_VOICE_RATE', '+15%').strip()
REEL_VOICE_PITCH = os.environ.get('REEL_VOICE_PITCH', '+10Hz').strip()
REEL_VOICE_VOLUME = os.environ.get('REEL_VOICE_VOLUME', '+25%').strip()
REEL_MAX_SPEECH_CHARS = 650           # حد نص القراءة (~45 ثانية) ضمن حد الريلز 90 ثانية
REEL_MAX_SECONDS = 80
REEL_MAX_NEWS_AGE_HOURS = 3           # الريل يُصنع من خبر نُشر على الصفحة خلال آخر 3 ساعات
REEL_FPS = 30
MAX_RETRIES_PER_NEWS = 3              # محاولات قبل التخلي عن الخبر
MAX_DB_INIT_ATTEMPTS = 5              # محاولات تهيئة قاعدة البيانات
# بلا صورة نظيفة: يُنشر الخبر بتصميم الصفحة (بطاقة) بدل تخطيه. REQUIRE_IMAGE=1 لإعادة الشرط
REQUIRE_IMAGE = os.environ.get('REQUIRE_IMAGE', '0').strip() in ('1', 'true', 'yes')
NEWS_CLEANUP_AFTER_DAYS = 7           # حذف الأخبار الأقدم من X أيام (زدنا من 3 إلى 7)
FETCH_INTERVAL_CYCLES = 3             # جلب أخبار كل X دورات (3×10=30 ثانية)
CLEANUP_INTERVAL_CYCLES = 120         # تنظيف كل X دورة (120×10=20 دقيقة)
LOOP_DELAY_SECONDS = 10               # انتظار بين الدورات
REQUEST_TIMEOUT = 8                   # timeout لطلبات RSS/الصور
FB_POST_TIMEOUT = 30                  # timeout للنشر على فيسبوك
IMAGE_QUALITY = 88                    # جودة JPEG (88 = توازن جيد)


# =====================================================
# الإيقاف اللطيف (graceful shutdown)
# =====================================================
_shutdown_requested = False


def _signal_handler(signum, _frame):
    """معالج إشارات الإيقاف لحاويات Docker / GitHub Actions / k8s."""
    global _shutdown_requested
    try:
        sig_name = signal.Signals(signum).name
    except (ValueError, AttributeError):
        sig_name = str(signum)
    logger.info(f"⛔ استلام إشارة {sig_name}، الإيقاف اللطيف بعد الدورة الحالية...")
    _shutdown_requested = True


def _interruptible_sleep(seconds: float) -> None:
    """انتظار يتوقف فوراً عند طلب الإيقاف."""
    end_wait = time.time() + seconds
    while not _shutdown_requested:
        remaining = end_wait - time.time()
        if remaining <= 0:
            break
        time.sleep(min(1.0, remaining))


# =====================================================
# قاعدة البيانات
# =====================================================
def init_db() -> bool:
    """تهيئة قاعدة البيانات. يُرجع True عند النجاح."""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        c.execute('''
            CREATE TABLE IF NOT EXISTS news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_hash TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                url TEXT,
                image_url TEXT,
                retry_count INTEGER DEFAULT 0,
                saved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                posted INTEGER DEFAULT 0,
                posted_at TIMESTAMP
            )
        ''')

        # ترقية قواعد البيانات القديمة: أعمدة الملخص والصفحة التي نُشر عليها الخبر
        existing = {row[1] for row in c.execute('PRAGMA table_info(news)')}
        for col in ('summary', 'posted_page', 'reel_pages', 'ai_json', 'tg_sent'):
            if col not in existing:
                c.execute(f'ALTER TABLE news ADD COLUMN {col} TEXT')

        c.execute('''
            CREATE TABLE IF NOT EXISTS reels (
                page_key TEXT PRIMARY KEY,
                last_at REAL NOT NULL
            )
        ''')

        # فهارس لتسريع الاستعلامات
        c.execute('CREATE INDEX IF NOT EXISTS idx_posted ON news(posted, retry_count)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_saved_at ON news(saved_at)')

        conn.commit()
        conn.close()
        logger.info(f"✅ قاعدة البيانات جاهزة: {DB_PATH}")
        return True
    except sqlite3.Error as e:
        logger.error(f"❌ خطأ SQLite في init_db: {e}")
        return False
    except Exception as e:
        logger.error(f"❌ خطأ عام في init_db: {e}")
        return False


def _title_hash(title: str) -> str:
    """حساب hash للعنوان للـ dedup الذكي.

    يُطبِّع العنوان قبل الـ hash:
    - يزيل علامات الترقيم
    - يدمج المسافات
    - يحول لـ lowercase

    هذا يجعل العناوين المتشابهة (مع اختلاف ترقيم/مسافات) تُعتبر نفس الخبر.
    """
    if not title:
        return ''
    # v26: تطبيع عربي محسّن لكشف أفضل للتكرار
    normalized = title

    # 1. توحيد الألف (أ، إ، آ) إلى ا
    normalized = re.sub(r'[أإآ]', 'ا', normalized)
    # 2. توحيد الياء (ى → ي)
    normalized = normalized.replace('ى', 'ي')
    # 3. توحيد التاء المربوطة (ة → ه)
    normalized = normalized.replace('ة', 'ه')
    # 4. إزالة التشكيل (الحركات)
    normalized = re.sub(r'[\u064B-\u0652\u0670\u0640]', '', normalized)
    # 5. احتفظ بحروف، أرقام، مسافات فقط
    normalized = re.sub(r'[^\w\s\u0600-\u06FF]', ' ', normalized)
    # 6. دمج المسافات وتصغير الحروف
    normalized = re.sub(r'\s+', ' ', normalized).strip().lower()

    if not normalized or len(normalized) < 10:
        return ''
    return hashlib.md5(normalized.encode('utf-8')).hexdigest()


def _is_same_story(c, title: str) -> bool:
    """نفس الحدث بصياغة مصدر آخر؟ (تشابه كلمات العنوان مع أخبار آخر 36 ساعة)"""
    kw = _key_words(title)
    if len(kw) < 3:
        return False
    for (other,) in c.execute("SELECT title FROM news WHERE saved_at >= datetime('now', '-36 hours')"):
        okw = _key_words(other)
        common = len(kw & okw)
        if common >= 3 and common / min(len(kw), len(okw) or 1) >= 0.6:
            return True
    return False


def save_news(title: str, url: str, image_url: str = '', summary: str = '') -> bool:
    """حفظ خبر مع dedup بـ hash. يُرجع True إذا تم الإدراج (خبر جديد).

    منذ v26: لا يحفظ الأخبار بدون صورة (REQUIRE_IMAGE=True).
    """
    if not title or len(title) < 10:
        return False
    # الأخبار بدون صورة في RSS تُحفظ إذا لها رابط: الصورة تُجلب لاحقاً من صفحة الخبر
    if REQUIRE_IMAGE and not image_url and not url:
        return False
    h = _title_hash(title)
    if not h:
        return False
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        if _is_same_story(c, title):
            conn.close()
            return False
        c.execute(
            'INSERT OR IGNORE INTO news (title_hash, title, url, image_url, summary) '
            'VALUES (?, ?, ?, ?, ?)',
            (h, title, url, image_url, summary)
        )
        inserted = c.rowcount > 0
        conn.commit()
        conn.close()
        return inserted
    except sqlite3.Error as e:
        logger.debug(f"خطأ في save_news: {e}")
        return False


def _find_article_image(article_url: str) -> str:
    """جلب صورة الخبر من صفحته (og:image / twitter:image) عند غيابها من RSS."""
    if not article_url:
        return ''
    try:
        resp = requests.get(article_url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
        if resp.status_code != 200:
            return ''
        soup = BeautifulSoup(resp.content, 'html.parser')
        for attrs in ({'property': 'og:image'}, {'name': 'og:image'},
                      {'name': 'twitter:image'}, {'property': 'twitter:image'}):
            tag = soup.find('meta', attrs=attrs)
            if tag and tag.get('content'):
                return _normalize_image_url(tag['content'], article_url)
    except Exception as e:
        logger.debug(f"خطأ في _find_article_image({article_url}): {e}")
    return ''


# ===== الترند: ما يبحث عنه العراقيون الآن (Google Trends، مجاني بلا مفتاح) =====
_trends_cache: Optional[List[str]] = None


def get_trends() -> List[str]:
    """مواضيع الترند في العراق (تُحدّث كل 30 دقيقة وتُخزن في قاعدة البيانات)."""
    global _trends_cache
    if _trends_cache is not None:
        return _trends_cache
    terms: List[str] = []
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)')
        row = conn.execute("SELECT v FROM kv WHERE k='trends'").fetchone()
        if row:
            data = json.loads(row[0])
            if time.time() - data.get('at', 0) < 1800:
                terms = data.get('terms', [])
        if not terms:
            r = requests.get('https://trends.google.com/trending/rss?geo=IQ',
                             headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT)
            if r.status_code == 200:
                terms = [e.title.strip() for e in feedparser.parse(r.content).entries
                         if e.get('title')][:20]
                conn.execute('INSERT OR REPLACE INTO kv VALUES (?, ?)',
                             ('trends', json.dumps({'at': time.time(), 'terms': terms},
                                                   ensure_ascii=False)))
                conn.commit()
                if terms:
                    logger.info(f"🔥 ترند العراق: {' | '.join(terms[:6])}")
        conn.close()
    except Exception as e:
        logger.debug(f"تعذر جلب الترند: {e}")
    _trends_cache = terms
    return terms


def trend_match(text: str) -> str:
    """الترند الذي يطابقه النص (كل كلماته المهمة موجودة)، أو ''."""
    words = _key_words(text)
    for term in get_trends():
        tw = _key_words(term)
        if len(tw) >= 2 and tw <= words:   # كلمتان على الأقل حتى لا تطابق "مباشر" كل شيء
            return term
    return ''


def get_unposted() -> Optional[Dict]:
    """جلب أول خبر لم يُنشر (ولم يتجاوز عدد المحاولات).

    مع REQUIRE_IMAGE: الخبر بدون صورة تُبحث صورته في صفحته؛
    إن لم توجد يُتخطّى نهائياً ويُجرَّب الخبر التالي.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        for _ in range(15):  # حد أقصى لمحاولات إيجاد خبر بصورة في المرة الواحدة
            c.execute('''
                SELECT id, title, url, image_url, retry_count, summary
                FROM news
                WHERE posted=0 AND retry_count < ?
                  AND saved_at >= datetime('now', '-24 hours')
                ORDER BY id DESC
                LIMIT 80
            ''', (MAX_RETRIES_PER_NEWS,))
            rows = c.fetchall()
            if not rows:
                break
            # الأولوية للخبر المطابق لما يبحث عنه العراقيون الآن (Google Trends)
            row = next((r for r in rows if trend_match(r[1] + ' ' + (r[5] or ''))), rows[0])
            news = {
                'id': row[0],
                'title': row[1],
                'url': row[2] or '',
                'image_url': row[3] or '',
                'retry_count': row[4],
                'summary': row[5] or '',
            }
            if not is_policy_safe(news) or not is_iraq_news(news['title'] + ' ' + news['summary']):
                c.execute('UPDATE news SET retry_count=? WHERE id=?',
                          (MAX_RETRIES_PER_NEWS, news['id']))
                conn.commit()
                logger.info(f"🚫 تخطي خبر مخالف لسياسات الربح: {news['title'][:50]}")
                continue
            image_url = news['image_url']
            if image_url and get_clean_image(image_url) is None:
                image_url = ''   # صورة RSS مرفوضة (شعار قناة) أو تالفة: نجرب صورة الصفحة
            if not image_url:
                found = _find_article_image(news['url'])
                if found and found != news['image_url'] and get_clean_image(found) is not None:
                    image_url = found
            if image_url:
                if image_url != news['image_url']:
                    c.execute('UPDATE news SET image_url=? WHERE id=?', (image_url, news['id']))
                    conn.commit()
                conn.close()
                news['image_url'] = image_url
                return news

            if not REQUIRE_IMAGE:
                if news['image_url']:
                    c.execute("UPDATE news SET image_url='' WHERE id=?", (news['id'],))
                    conn.commit()
                conn.close()
                news['image_url'] = ''   # بطاقة بتصميم الصفحة بدل صورة عليها شعار
                return news
            # لا صورة صالحة: تخطٍّ نهائي
            c.execute('UPDATE news SET retry_count=? WHERE id=?',
                      (MAX_RETRIES_PER_NEWS, news['id']))
            conn.commit()
            logger.debug(f"تخطي خبر بدون صورة: {news['title'][:50]}")
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ في get_unposted: {e}")
    return None


def _skip_news(news_id: int) -> None:
    """تخطي خبر نهائياً (لا يُنشر)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('UPDATE news SET retry_count=? WHERE id=?', (MAX_RETRIES_PER_NEWS, news_id))
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ في _skip_news: {e}")


def mark_posted(news_id: int, pages: str = '') -> None:
    """تعليم الخبر كمنشور (مع حفظ الصفحة/الصفحات التي نُشر عليها)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            'UPDATE news SET posted=1, posted_at=CURRENT_TIMESTAMP, posted_page=? WHERE id=?',
            (pages, news_id)
        )
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ في mark_posted({news_id}): {e}")


def increment_retry(news_id: int) -> int:
    """زيادة عداد المحاولات. يُرجع القيمة الجديدة (للقرار: إعادة محاولة أم تخطي)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('UPDATE news SET retry_count = retry_count + 1 WHERE id=?', (news_id,))
        c.execute('SELECT retry_count FROM news WHERE id=?', (news_id,))
        row = c.fetchone()
        conn.commit()
        conn.close()
        return row[0] if row else 0
    except sqlite3.Error as e:
        logger.warning(f"خطأ في increment_retry({news_id}): {e}")
        return 0


def cleanup_old() -> int:
    """حذف الأخبار القديمة. يُرجع عدد المحذوفات."""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "DELETE FROM news WHERE saved_at < datetime('now', ?)",
            (f'-{NEWS_CLEANUP_AFTER_DAYS} days',)
        )
        deleted = c.rowcount
        conn.commit()
        conn.close()
        return deleted
    except sqlite3.Error as e:
        logger.warning(f"خطأ في cleanup_old: {e}")
        return 0


# =====================================================
# جلب الأخبار (متوازي الآن - تسريع 8x)
# =====================================================
_SUMMARY_BOILERPLATE = re.compile(
    r'(The post .*|ظهرت المقالة .*|ظهر المقال .*|اقرأ المزيد.*|Read more.*|\[…\]|\[\.\.\.\])',
    re.IGNORECASE | re.DOTALL,
)


def clean_summary(summary_html: str, title: str = '') -> str:
    """تحويل ملخص RSS (HTML) إلى نص قصير نظيف، أو '' إن كان مكرراً للعنوان."""
    if not summary_html:
        return ''
    try:
        text = BeautifulSoup(summary_html, 'html.parser').get_text(' ')
    except Exception:
        text = re.sub(r'<[^>]+>', ' ', summary_html)
    text = _SUMMARY_BOILERPLATE.sub('', text)
    text = re.sub(r'\s+', ' ', text).strip(' .-–|')
    if len(text) < 25:
        return ''
    if title and (_title_hash(text[:len(title)]) == _title_hash(title) or text in title):
        return ''
    if len(text) > SUMMARY_MAX_CHARS:
        cut = text[:SUMMARY_MAX_CHARS]
        # القطع عند نهاية جملة أو كلمة
        end = max(cut.rfind('.'), cut.rfind('،'), cut.rfind('؟'))
        cut = cut[:end + 1] if end > SUMMARY_MAX_CHARS // 2 else cut[:cut.rfind(' ')] + '...'
        text = cut
    return text


HASHTAG_KEYWORDS: Tuple[str, ...] = (
    'بغداد', 'البصرة', 'الموصل', 'أربيل', 'كركوك', 'النجف', 'كربلاء',
    'السليمانية', 'الأنبار', 'ديالى', 'بابل', 'ذي قار', 'ميسان', 'واسط',
    'صلاح الدين', 'دهوك', 'المثنى', 'الديوانية', 'نينوى',
)


# =====================================================
# الامتثال لسياسات الربح من فيسبوك + إعادة الصياغة
# =====================================================
# محتوى ممنوع من الربح أو يقيّد الوصول: العنف الصادم، الانتحار، الإثارة المضللة
_UNSAFE_PATTERN = re.compile(
    r'(أشلاء|جثث|جثة|مقطّع|مقطعة|ذبح|نحر|قطع رأس|إعدام ميداني|مشاهد مروعة|مشاهد صادمة|'
    r'فيديو صادم|فيديو مروع|بالفيديو|لحظة مقتل|لحظة انفجار|دماء|انتحار|ينتحر|انتحرت|'
    r'اغتصاب|تحرش جنسي|إباحي|صور فاضحة|\+18|شاهد قبل الحذف|لن تصدق)'
)
# عبارات استدراج التفاعل (Engagement bait) تُزال من النصوص
_BAIT_PATTERN = re.compile(
    r'(شارك(?:وا)?\s+(?:المنشور|الخبر)|اكتب(?:وا)?\s+(?:تم|كلمة)|علّق(?:وا)?\s+ب|'
    r'لايك\s+و|منشن|اعمل(?:وا)?\s+لايك|تابع(?:ونا|وا)\s+ليصلكم)[^.!؟\n]*'
)


def is_policy_safe(news: Dict) -> bool:
    """فحص سريع بلا ذكاء اصطناعي: يرفض العنف الصادم والإثارة والمحتوى الجنسي."""
    text = f"{news.get('title', '')} {news.get('summary', '')}"
    return not _UNSAFE_PATTERN.search(text)


_SOURCE_NAMES = {
    'alsumaria.tv': 'السومرية', 'ina.iq': 'وكالة الأنباء العراقية', 'rudaw.net': 'رووداو',
    'aljazeera.net': 'الجزيرة نت', 'skynewsarabia.com': 'سكاي نيوز عربية', 'dw.com': 'DW عربية',
    'bbc.com': 'بي بي سي عربي', 'bbc.co.uk': 'بي بي سي عربي', 'bbci.co.uk': 'بي بي سي عربي',
    'alarabiya.net': 'العربية', 'cnn.com': 'سي إن إن بالعربية', 'rt.com': 'آر تي عربي',
    'france24.com': 'فرانس 24', 'aawsat.com': 'الشرق الأوسط', 'al-furatnews.com': 'الفرات نيوز',
    'aliraqnews.com': 'العراق نيوز', 'almasalah.com': 'المسلة', 'iraqakhbar.com': 'أخبار العراق',
    'iraqpaper.com': 'الصحيفة العراقية', 'kitabat.com': 'كتابات', 'sotaliraq.com': 'صوت العراق',
    'iraq-businessnews.com': 'أخبار الأعمال العراقية', '24.ae': '24 الإماراتي',
    'ultrasawt.com': 'ألترا صوت', 'alsabaah.iq': 'جريدة الصباح', 'baghdadtoday.news': 'بغداد اليوم',
    'alaalem.com': 'العالم الجديد', 'almadapaper.net': 'المدى', 'annahar.com': 'النهار',
    'aa.com.tr': 'الأناضول', 'alquds.co.uk': 'القدس العربي',
}
_TG_NAMES = {'media964': '964', 'utviraq': 'UTV', 'baghdadtoday': 'بغداد اليوم',
             'rudawarabic': 'رووداو'}


def source_name(url: str) -> str:
    """اسم المصدر بالعربي (بلا رابط: الروابط في النص تقلل الوصول)."""
    host = urlparse(url or '').netloc.lower()
    if host == 't.me':
        ch = urlparse(url).path.strip('/').split('/')[0].lower()
        return _TG_NAMES.get(ch, ch)
    for dom, name in _SOURCE_NAMES.items():
        if host == dom or host.endswith('.' + dom):
            return name
    host = re.sub(r'^(www\.|m\.|ar\.|arabic\.|rss\.|feeds\.)', '', host)
    return host.split('.')[0] if host else ''   # بلا نقطة حتى لا يتحول لرابط


_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "safe": {"type": "boolean"},
        "reason": {"type": "string"},
        "headline": {"type": "string"},
        "post_text": {"type": "string"},
        "hook": {"type": "string"},
        "reel_script": {"type": "string"},
    },
    "required": ["safe", "reason", "headline", "post_text", "hook", "reel_script"],
    "additionalProperties": False,
}

_AI_SYSTEM = """أنت محرر أخبار عراقي لصفحات فيسبوك تلتزم بسياسات تحقيق الربح من المحتوى في Meta.
تستلم خبراً من مصدر إخباري، ومهمتك إنتاج محتوى أصلي من دون تغيير أي معلومة.

القواعد:
1. الدقة أولاً: لا تضف أي معلومة أو رقم أو اسم أو تفسير غير موجود في نص الخبر. لا تخمّن. لا تبالغ.
2. safe = false إذا كان الخبر يحوي: عنفاً صادماً أو وصفاً دموياً تفصيلياً، انتحاراً، محتوى جنسياً، خطاب كراهية أو تحريضاً طائفياً، ادعاءات صحية أو علمية مضللة، أو إذا كان النص غير مفهوم أو ليس خبراً. اكتب السبب في reason. الأخبار السياسية والأمنية العادية (اعتقال، قصف، حادث) مسموحة إذا كانت بلا تفاصيل دموية.
3. headline: عنوان جديد بصياغتك (فصحى مبسطة)، واضح وغير مضلل، بلا كلمة "عاجل" إلا إذا كان الخبر عاجلاً فعلاً، وبلا تهويل أو أسلوب "لن تصدق".
4. post_text: من 2 إلى 4 جمل بصياغتك الخاصة (فصحى مبسطة) تلخص الخبر وتضيف سياقاً موجوداً في النص فقط. ممنوع نسخ جمل المصدر حرفياً. ممنوع عبارات استدراج التفاعل مثل "شارك" أو "اكتب تم" أو "علّق" أو "لايك".
5. hook: جملة افتتاح قصيرة جداً (من 4 إلى 9 كلمات) باللهجة العراقية، تشد المشاهد في أول 3 ثوانٍ وتوضح لماذا يهمه الخبر (مثل: "خبر يهم كل موظف وطالب، اسمعوه!"). يجب أن تكون صادقة ومطابقة للخبر: ممنوع التهويل أو الوعود الكاذبة أو "لن تصدق" أو إخفاء الموضوع لإجبار المشاهدة.
6. reel_script: نص يقرأه مذيع آلي عراقي، بهذا الترتيب: جملة الهوك نفسها، ثم الخبر كاملاً بكل معلوماته بالعربية الفصحى الواضحة كما يقرأها مذيع نشرة عراقي (جمل قصيرة، بلا أقواس أو رموز أو اختصارات، الأرقام والوحدات مكتوبة كاملة مثل "تسعمئة كيلوغرام")، ثم جملة ختام قصيرة باللهجة العراقية من دون طلب لايك أو مشاركة. الطول بين 70 و140 كلمة، ولا يتجاوز 900 حرف.
أعد JSON فقط حسب المخطط."""

_ai_client = None


def _get_ai_client():
    global _ai_client
    if _ai_client is None:
        import anthropic
        _ai_client = anthropic.Anthropic(max_retries=2, timeout=90.0)
    return _ai_client


def ai_rewrite(news: Dict, body: str = '') -> Optional[Dict]:
    """إعادة صياغة الخبر بـ Claude (مخزنة في قاعدة البيانات). None عند التعذر."""
    if not AI_ENABLED:
        return None
    news_id = news.get('id')
    if news.get('ai'):
        return news['ai']
    if news_id:
        try:
            conn = sqlite3.connect(DB_PATH)
            row = conn.execute('SELECT ai_json FROM news WHERE id=?', (news_id,)).fetchone()
            conn.close()
            if row and row[0]:
                news['ai'] = json.loads(row[0])
                return news['ai']
        except (sqlite3.Error, ValueError):
            pass
    if not body:
        body = fetch_article_text(news.get('url', ''), news.get('title', ''), 2500) or ''
    user = (f"المصدر: {source_name(news.get('url', ''))}\n"
            f"العنوان: {news.get('title', '')}\n"
            f"الملخص: {news.get('summary', '')}\n"
            f"نص الخبر: {body[:3000]}")
    if AI_PROVIDER == 'github':
        data = _github_models_call(user)
        if data is None:
            return None
    else:
        data = _claude_call(user)
        if data is None:
            return None
    for k in ('headline', 'post_text', 'hook', 'reel_script'):
        data[k] = _BAIT_PATTERN.sub('', data.get(k, '') or '').strip()
    news['ai'] = data
    if news_id:
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.execute('UPDATE news SET ai_json=? WHERE id=?',
                         (json.dumps(data, ensure_ascii=False), news_id))
            conn.commit()
            conn.close()
        except sqlite3.Error:
            pass
    return data


_gh_models_blocked = False


def _gh_usage_today(increment: bool = False) -> int:
    """عدد طلبات GitHub Models اليوم (للبقاء ضمن الحد المجاني)."""
    day = datetime.utcnow().strftime('%Y-%m-%d')
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)')
        row = conn.execute('SELECT v FROM kv WHERE k=?', ('gh_models_' + day,)).fetchone()
        n = int(row[0]) if row else 0
        if increment:
            n += 1
            conn.execute('INSERT OR REPLACE INTO kv VALUES (?, ?)', ('gh_models_' + day, str(n)))
            conn.commit()
        conn.close()
        return n
    except (sqlite3.Error, ValueError):
        return 0


def _github_models_call(user: str) -> Optional[Dict]:
    """GitHub Models (مجاني ضمن حد يومي). None عند التعذر أو انتهاء الحصة."""
    global _gh_models_blocked
    if _gh_models_blocked or _gh_usage_today() >= GH_MODELS_DAILY_LIMIT:
        return None
    try:
        _gh_usage_today(increment=True)
        r = requests.post(
            'https://models.github.ai/inference/chat/completions',
            headers={'Authorization': f'Bearer {GH_MODELS_TOKEN}',
                     'Content-Type': 'application/json'},
            json={'model': GH_MODEL, 'temperature': 0.7,
                  'response_format': {'type': 'json_object'},
                  'messages': [
                      {'role': 'system', 'content': _AI_SYSTEM +
                       '\nالمفاتيح المطلوبة في JSON: safe, reason, headline, post_text, hook, reel_script.'},
                      {'role': 'user', 'content': user}]},
            timeout=60)
        if r.status_code in (401, 403, 429):
            _gh_models_blocked = True   # حصة منتهية أو صلاحية ناقصة: نكمل بدون ذكاء اصطناعي
            logger.warning(f"⚠️ GitHub Models غير متاح الآن ({r.status_code}): {r.text[:150]}")
            return None
        r.raise_for_status()
        try:
            content = r.json()['choices'][0]['message']['content'] or ''
        except (ValueError, KeyError, IndexError, TypeError):
            logger.warning(f"⚠️ رد غير متوقع من GitHub Models ({r.status_code}, "
                           f"{r.headers.get('content-type')}): {r.text[:200]!r}")
            return None
        m = re.search(r'\{.*\}', content, re.S)   # قد يأتي الـ JSON داخل ```json
        if not m:
            logger.warning(f"⚠️ رد بلا JSON من GitHub Models: {content[:200]!r}")
            return None
        data = json.loads(m.group(0))
        if not all(k in data for k in ('safe', 'headline', 'post_text', 'reel_script')):
            return None
        data['safe'] = data.get('safe') not in (False, 'false', 'False', 0)
        data.setdefault('reason', '')
        return data
    except Exception as e:
        logger.warning(f"⚠️ تعذرت إعادة الصياغة (GitHub Models): {type(e).__name__}: {e}")
        return None


def _claude_call(user: str) -> Optional[Dict]:
    try:
        client = _get_ai_client()
        resp = client.beta.messages.create(
            model=AI_MODEL,
            max_tokens=8000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=_AI_SYSTEM,
            output_config={"effort": AI_EFFORT, "format": {"type": "json_schema", "schema": _AI_SCHEMA}},
            messages=[{"role": "user", "content": user}],
        )
        if resp.stop_reason == "refusal":
            data = {"safe": False, "reason": "refusal", "headline": "", "post_text": "", "reel_script": ""}
        elif resp.stop_reason == "max_tokens":
            logger.warning("⚠️ رد الذكاء الاصطناعي اقتُطع (max_tokens)")
            return None
        else:
            text = next((b.text for b in resp.content if b.type == "text"), '')
            data = json.loads(text)
        return data
    except Exception as e:
        logger.warning(f"⚠️ تعذرت إعادة الصياغة بالذكاء الاصطناعي: {type(e).__name__}: {e}")
        return None


def display_title(news: Dict) -> str:
    """العنوان المعروض: المعاد صياغته إن وجد، وإلا الأصلي."""
    return ((news.get('ai') or {}).get('headline') or news.get('title', '')).strip()


def build_caption(news: Dict, page_config: Dict) -> str:
    """نص المنشور: عنوان + نص (معاد صياغته إن توفر الذكاء الاصطناعي) + المصدر + وسوم."""
    ai_data = news.get('ai') or {}
    title = (ai_data.get('headline') or news.get('title', '')).strip()
    summary = (ai_data.get('post_text') or news.get('summary', '')).strip()
    summary = _BAIT_PATTERN.sub('', summary).strip()
    text = f"{title} {summary}"
    tags = ['#العراق']
    for kw in HASHTAG_KEYWORDS:
        if kw in text and len(tags) < 4:
            tags.append('#' + kw.replace(' ', '_'))
    trend = trend_match(f"{news.get('title', '')} {news.get('summary', '')}")
    if trend:
        tags.insert(1, '#' + re.sub(r'\s+', '_', trend.strip()))
    if page_config.get('name'):
        tags.append('#' + page_config['name'].replace(' ', '_'))
    hook = (ai_data.get('hook') or make_hook(news)).strip()
    # المنشور يُقرأ ولا يُسمع: "اسمعوه" تصير "التفاصيل 👇"
    hook = re.sub(r'(،\s*)?(اسمعوه( للآخر)?|ركزوا ويانا|وهاي التفاصيل|لا تفوته)!?$', '، التفاصيل 👇', hook)
    parts = [f"{hook}\n{title}"]
    if summary:
        parts.append(summary)
    src = source_name(news.get('url', ''))
    if src:
        parts.append(f"📰 المصدر: {src}")
    parts.append(' '.join(tags))
    return '\n\n'.join(parts)


def build_reel_caption(news: Dict, page_config: Dict) -> str:
    """وصف الريل: قصير (أقل من 400 حرف كما ينصح فيسبوك) = هوك + عنوان + وسوم، بلا روابط."""
    ai_data = news.get('ai') or {}
    hook = (ai_data.get('hook') or make_hook(news)).strip()
    hook = re.sub(r'(،\s*)?(اسمعوه( للآخر)?|ركزوا ويانا|وهاي التفاصيل|لا تفوته)!?$', '', hook).strip(' ،')
    title = display_title(news)
    tags = ['#العراق', '#أخبار_العراق']
    for kw in HASHTAG_KEYWORDS:
        if kw in title and len(tags) < 4:
            tags.append('#' + kw.replace(' ', '_'))
    if page_config.get('name'):
        tags.append('#' + page_config['name'].replace(' ', '_'))
    trend = trend_match(f"{news.get('title', '')} {news.get('summary', '')}")
    if trend:
        tags.insert(1, '#' + re.sub(r'\s+', '_', trend.strip()))
    tags.append('#ريلز')
    src = source_name(news.get('url', ''))
    text = f"{hook} 👇\n{title}" + (f"\n📰 {src}" if src else '')
    room = 395 - len(' '.join(tags)) - 2
    if len(text) > room:
        text = text[:room].rsplit(' ', 1)[0] + '…'
    return text + '\n\n' + ' '.join(tags)


def is_iraq_news(text: str) -> bool:
    """التحقق من أن الخبر يتعلق بالعراق."""
    if not text:
        return False
    return any(kw in text for kw in IRAQ_KEYWORDS)


def _normalize_image_url(image_url: str, source_url: str) -> str:
    """تحويل URL الصورة النسبي إلى مطلق (إصلاح بق في v23)."""
    if not image_url:
        return ''
    image_url = image_url.strip()
    if image_url.startswith(('http://', 'https://')):
        return image_url
    if not source_url:
        return ''
    try:
        return urljoin(source_url, image_url)
    except (ValueError, TypeError):
        return ''


def extract_image(entry, source_url: str = '') -> str:
    """استخراج صورة من خبر RSS مع تطبيع URL."""
    try:
        # من media_content
        if hasattr(entry, 'media_content') and entry.media_content:
            for m in entry.media_content:
                url = m.get('url', '')
                if url:
                    return _normalize_image_url(url, source_url)

        # من media_thumbnail
        if hasattr(entry, 'media_thumbnail') and entry.media_thumbnail:
            url = entry.media_thumbnail[0].get('url', '')
            if url:
                return _normalize_image_url(url, source_url)

        # من enclosures
        if hasattr(entry, 'enclosures') and entry.enclosures:
            for enc in entry.enclosures:
                if 'image' in enc.get('type', ''):
                    url = enc.get('href', '') or enc.get('url', '')
                    if url:
                        return _normalize_image_url(url, source_url)

        # من summary (HTML)
        if hasattr(entry, 'summary') and entry.summary:
            soup = BeautifulSoup(entry.summary, 'html.parser')
            img = soup.find('img')
            if img and img.get('src'):
                return _normalize_image_url(img['src'], source_url)
    except Exception as e:
        logger.debug(f"خطأ في extract_image: {e}")
    return ''


_TG_JUNK = re.compile(r'(متابعتنا|يمكنكم متابعة|Facebook|Instagram|YouTube|واتساب|اشترك|للاشتراك|رابط القناة|تابعونا|إعلان|للإعلان|t\.me/|https?://)')


def _fetch_telegram(channel: str) -> List[Dict]:
    """أخبار قناة تيليغرام عامة من صفحة المعاينة t.me/s/<channel> (بلا مفتاح)."""
    items: List[Dict] = []
    resp = requests.get(f'https://t.me/s/{channel}', timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
    if resp.status_code != 200:
        return items
    soup = BeautifulSoup(resp.text, 'html.parser')
    for msg in soup.select('div.tgme_widget_message')[-15:]:
        post = msg.get('data-post', '')
        tdiv = msg.select_one('div.tgme_widget_message_text')
        if not post or not tdiv:
            continue
        for br in tdiv.find_all('br'):
            br.replace_with('\n')
        lines = [re.sub(r'#\S+', '', l).strip(' .-–|') for l in tdiv.get_text().split('\n')]
        lines = [l for l in lines if len(l) > 3 and not _TG_JUNK.search(l)]
        if not lines:
            continue
        title = re.sub(r'^[^\w«"(]+', '', lines[0]).strip()   # إزالة رموز/إيموجي البداية
        if len(title) < 15 or len(title) > 220:
            continue
        summary = ' '.join(lines[1:])
        if not is_iraq_news(title + ' ' + summary):
            continue
        image_url = ''
        ph = msg.select_one('a.tgme_widget_message_photo_wrap')
        if ph:
            m = re.search(r"background-image:url\('([^']+)'\)", ph.get('style', ''))
            if m:
                image_url = m.group(1)
        items.append({'title': title, 'url': f'https://t.me/{post}', 'image_url': image_url,
                      'summary': clean_summary(summary, title)})
    return items


def _fetch_from_source(source: str) -> List[Dict]:
    """جلب الأخبار من مصدر واحد (يُنفّذ بالتوازي)."""
    news_items: List[Dict] = []
    try:
        if source.startswith('tg:'):
            return _fetch_telegram(source[3:])
        resp = requests.get(source, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
        if resp.status_code != 200:
            logger.debug(f"{source} رد بـ {resp.status_code}")
            return news_items

        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:15]:
            try:
                title = entry.get('title', '').strip()
                url = entry.get('link', '')
                if not title or len(title) < 10:
                    continue
                summary = entry.get('summary', '')
                if source in REGIONAL_SOURCES:
                    if not is_iraq_news(title):
                        continue
                elif not is_iraq_news(title + ' ' + summary):
                    continue
                image_url = extract_image(entry, source)
                news_items.append({
                    'title': title,
                    'url': url,
                    'image_url': image_url,
                    'summary': clean_summary(summary, title),
                })
            except Exception as e:
                logger.debug(f"خطأ في entry من {source}: {e}")
                continue
    except requests.exceptions.Timeout:
        logger.debug(f"timeout: {source}")
    except requests.exceptions.RequestException as e:
        logger.debug(f"خطأ شبكة {source}: {e}")
    except Exception as e:
        logger.debug(f"خطأ غير متوقع {source}: {e}")

    return news_items


def fetch_news() -> List[Dict]:
    """جلب الأخبار من جميع المصادر بالتوازي."""
    all_news: List[Dict] = []
    overall_timeout = REQUEST_TIMEOUT * 2 + 5

    with ThreadPoolExecutor(max_workers=len(NEWS_SOURCES)) as executor:
        futures = {executor.submit(_fetch_from_source, src): src for src in NEWS_SOURCES}
        try:
            for future in as_completed(futures, timeout=overall_timeout):
                try:
                    items = future.result(timeout=1)
                    all_news.extend(items)
                except Exception as e:
                    logger.debug(f"فشل {futures[future]}: {e}")
        except FuturesTimeoutError:
            logger.warning(f"⏱️ timeout عام في fetch_news ({overall_timeout}s)")
        except Exception as e:
            logger.warning(f"خطأ غير متوقع في fetch_news: {e}")

    return all_news


# =====================================================
# توليد الصور
# =====================================================
def download_image(url: str) -> Optional[Image.Image]:
    """تحميل صورة من URL."""
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers=IMAGE_HEADERS, stream=True)
        if resp.status_code == 200:
            img = Image.open(io.BytesIO(resp.content))
            return img.convert('RGB')
    except requests.exceptions.RequestException as e:
        logger.debug(f"فشل تحميل {url}: {e}")
    except (OSError, IOError) as e:
        logger.debug(f"خطأ معالجة الصورة {url}: {e}")
    except Exception as e:
        logger.debug(f"خطأ غير متوقع للصورة {url}: {e}")
    return None


# =====================================================
# تنظيف صور الأخبار من شعارات القنوات
# =====================================================
# قص الحواف: شعارات القنوات وحقوق المصورين تكون عادة في الزوايا والأطراف
LOGO_CROP_TOP = 0.12
LOGO_CROP_BOTTOM = 0.10
LOGO_CROP_SIDES = 0.07
# كلمات تدل على صورة/بطاقة عليها هوية قناة (تُرفض الصورة كاملة)
_BRAND_PATTERN = re.compile(
    r'(www|https?|\.com|\.net|\.tv|\.iq|\.org|\.ae|السومرية|الشرقية|الفرات|رووداو|روداو|'
    r'شفق|دجلة|العهد|الرابعة|'
    r'\b(?:UTV|NRT|Rudaw|Alsumaria|Alsharqiya|Shafaq|Dijlah|Kurdistan24|AlAhad|AlRabiaa|'
    r'INA|Reuters|AFP|Getty|alamy|shutterstock)\b)',
    re.IGNORECASE,
)
_clean_image_cache: Dict[str, Optional[Image.Image]] = {}


def _ocr_words(img: Image.Image) -> List[Tuple[str, int]]:
    """كلمات النص في الصورة (Tesseract عربي+إنجليزي). [] إن لم يكن مثبتاً."""
    if not shutil.which('tesseract'):
        return []
    try:
        small = img.copy()
        small.thumbnail((1280, 1280))
        with tempfile.NamedTemporaryFile(suffix='.png') as tmp:
            small.save(tmp.name)
            out = subprocess.run(
                ['tesseract', tmp.name, '-', '-l', 'ara+eng', '--psm', '11', 'tsv'],
                capture_output=True, text=True, timeout=40)
        words: List[Tuple[str, int]] = []
        for line in out.stdout.splitlines()[1:]:
            cols = line.split('\t')
            if len(cols) == 12 and cols[11].strip():
                try:
                    conf = int(float(cols[10]))
                except ValueError:
                    continue
                words.append((cols[11].strip(), conf))
        return words
    except Exception as e:
        logger.debug(f"خطأ OCR: {e}")
        return []


def is_branded_image(img: Image.Image) -> bool:
    """صورة عليها هوية قناة (موقع/اسم قناة) أو بطاقة نصية (كثير من الكتابة)."""
    words = _ocr_words(img)
    if not words:
        return False
    text = ' '.join(w for w, c in words if c >= 55)
    if _BRAND_PATTERN.search(text):
        return True
    solid = [w for w, c in words if c >= 75 and len(w) >= 3]
    return len(solid) >= 8


def get_clean_image(url: str) -> Optional[Image.Image]:
    """تحميل صورة الخبر وتنظيفها من الشعارات.

    - ترفض الصور التي عليها اسم/موقع قناة أو كتابة كثيرة (بطاقات القنوات)
    - تقص حواف الصورة حيث توضع الشعارات وحقوق المصورين عادة
    تعيد None إن كانت الصورة غير صالحة.
    """
    if not url:
        return None
    if url in _clean_image_cache:
        cached = _clean_image_cache[url]
        return cached.copy() if cached is not None else None
    img = download_image(url)
    result: Optional[Image.Image] = None
    if img is not None and min(img.size) >= 200:
        if is_branded_image(img):
            logger.info(f"🚫 صورة عليها شعار/هوية قناة، استُبعدت: {url[:80]}")
        else:
            w, h = img.size
            box = (int(w * LOGO_CROP_SIDES), int(h * LOGO_CROP_TOP),
                   int(w * (1 - LOGO_CROP_SIDES)), int(h * (1 - LOGO_CROP_BOTTOM)))
            result = img.crop(box)
    _clean_image_cache[url] = result
    return result.copy() if result is not None else None


def wrap_text(text: str, font, max_width: int, draw) -> List[str]:
    """تقسيم النص إلى أسطر تناسب العرض."""
    words = text.split()
    lines: List[str] = []
    current: List[str] = []
    for word in words:
        test = ' '.join(current + [word])
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current.append(word)
        else:
            if current:
                lines.append(' '.join(current))
            current = [word]
    if current:
        lines.append(' '.join(current))
    return lines


def fast_gradient(
    width: int,
    height: int,
    start_color: Tuple[int, int, int],
    end_color: Tuple[int, int, int],
    vertical: bool = True
) -> Image.Image:
    """رسم تدرج لوني سريع.

    v23 كان يستخدم Python loop يرسم سطراً سطراً (بطيء جداً).
    v24 يستخدم Image.linear_gradient + ImageOps.colorize - كله بكود C داخلي.
    تسريع تقريباً 20x.
    """
    # linear_gradient يولّد grayscale 256x256: أسود فوق، أبيض تحت
    if vertical:
        grad = Image.linear_gradient('L').resize((width, height))
    else:
        # تدوير 90° عكس عقارب الساعة: أسود يصير على اليسار
        grad = Image.linear_gradient('L').rotate(90, expand=True).resize((width, height))
    # colorize: أسود → start_color، أبيض → end_color
    return ImageOps.colorize(grad, start_color, end_color)


def _ink_origin(draw, text: str, font, cx: float, cy: float) -> Tuple[int, int]:
    """نقطة رسم النص بحيث يتوسّط شكله المرئي فعلياً حول (cx, cy).

    textbbox يعيد إزاحة أعلى الحروف عن نقطة الرسم؛ تجاهلها كان يُنزل النص
    عن مكانه (نص الشارة والشعار كانا يخرجان من إطارهما).
    """
    l, t, r, b = draw.textbbox((0, 0), text, font=font)
    return int(round(cx - (l + r) / 2)), int(round(cy - (t + b) / 2))


def _draw_breaking_news_badge(draw, x: int, y: int, font, accent_color: tuple) -> int:
    """شارة 'خبر عاجل' احترافية مع نقطة بث مباشر.

    تعيد عرض الشارة عند الانتهاء.
    """
    text_ar = ar(BADGE_TEXT)
    padding_x, padding_y = 22, 10
    bbox = draw.textbbox((0, 0), text_ar, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    w = tw + padding_x * 2 + 30  # 30 للدائرة الحمراء
    h = th + padding_y * 2 + 4

    # خلفية الشارة - مستطيل مدور باللون الأحمر
    try:
        draw.rounded_rectangle(
            [x, y, x + w, y + h],
            radius=h // 2,
            fill=accent_color,
            outline=(255, 255, 255),
            width=2,
        )
    except AttributeError:
        # PIL قديم بدون rounded_rectangle
        draw.rectangle(
            [x, y, x + w, y + h],
            fill=accent_color, outline=(255, 255, 255), width=2,
        )

    # دائرة بيضاء (بث مباشر)
    dot_size = 12
    dot_x = x + w - padding_x - dot_size // 2 - 4
    dot_y = y + h // 2
    draw.ellipse(
        [dot_x - dot_size // 2, dot_y - dot_size // 2,
         dot_x + dot_size // 2, dot_y + dot_size // 2],
        fill=(255, 255, 255),
    )
    inner = 5
    draw.ellipse(
        [dot_x - inner // 2, dot_y - inner // 2,
         dot_x + inner // 2, dot_y + inner // 2],
        fill=accent_color,
    )

    # النص
    text_cx = x + padding_x + tw / 2
    draw.text(_ink_origin(draw, text_ar, font, text_cx, y + h / 2),
              text_ar, font=font, fill=(255, 255, 255))

    return w


def _draw_page_logo(draw, cx: int, cy: int, radius: int, page_config: Dict, font) -> None:
    """رسم شعار الصفحة (دائرة بحرف أول)."""
    p = page_config
    # الإطار الخارجي
    draw.ellipse(
        [cx - radius - 3, cy - radius - 3, cx + radius + 3, cy + radius + 3],
        outline=p['deco_color'],
        width=3,
    )
    # الدائرة الداخلية (الخلفية)
    draw.ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        fill=p['bar_grad_start'],
        outline=p['border1'],
        width=2,
    )

    # حرف الشعار
    letter_ar = ar(p.get('logo_letter', p['name'][0] if p.get('name') else ''))
    lx, ly = _ink_origin(draw, letter_ar, font, cx, cy)

    # ظل دقيق
    for dx, dy in [(-1, -1), (1, 1)]:
        draw.text((lx + dx, ly + dy), letter_ar, font=font, fill=p['glow'])
    # الحرف الرئيسي
    draw.text((lx, ly), letter_ar, font=font, fill=p['bar_text'])


def _draw_calendar_icon(draw, x: int, y: int, size: int, color: tuple) -> None:
    """رسم أيقونة تقويم بسيطة."""
    try:
        draw.rounded_rectangle(
            [x, y + 4, x + size, y + size],
            radius=3, outline=color, width=2,
        )
    except AttributeError:
        draw.rectangle(
            [x, y + 4, x + size, y + size],
            outline=color, width=2,
        )
    # خط علوي يفصل العنوان عن الأيام
    draw.line(
        [(x, y + 12), (x + size, y + 12)],
        fill=color, width=2,
    )
    # الحلقتان العلويتان
    draw.line([(x + 7, y), (x + 7, y + 8)], fill=color, width=2)
    draw.line([(x + size - 7, y), (x + size - 7, y + 8)], fill=color, width=2)


def create_post_image(
    title: str,
    image_url: str,
    page_config: Dict
) -> Optional[Image.Image]:
    """إنشاء صورة المنشور بالتصميم الاحترافي الجديد (v26).

    التصميم الجديد:
      - شارة 'خبر عاجل' حمراء في الزاوية العلوية اليسرى
      - شعار الصفحة (دائرة بالحرف الأول) في الزاوية العلوية اليمنى
      - عنوان الخبر بخط واضح وظل احترافي
      - شريط سفلي: تاريخ النشر + اسم الصفحة
    """
    try:
        p = page_config
        W, H = 1200, 850
        BAR = 100  # شريط أكبر للأناقة
        PAD = 22

        canvas = Image.new('RGB', (W, H), (0, 0, 0))

        # ===== الشريطان العلوي والسفلي =====
        top_bar = fast_gradient(W, BAR, p['bar_grad_start'], p['bar_grad_end'], vertical=True)
        canvas.paste(top_bar, (0, 0))
        bottom_bar = fast_gradient(W, BAR, p['bar_grad_end'], p['bar_grad_start'], vertical=True)
        canvas.paste(bottom_bar, (0, H - BAR))

        draw = ImageDraw.Draw(canvas)

        # ===== الحدود الخارجية =====
        draw.rectangle([0, 0, W - 1, H - 1], outline=p['border1'], width=5)
        inner = 14
        draw.rectangle([inner, inner, W - inner, H - inner], outline=p['border2'], width=2)

        # ===== صورة الخبر داخل الإطار =====
        ix = PAD
        iy = BAR + PAD // 2
        iw = W - PAD * 2
        ih = H - BAR * 2 - PAD

        news_image = get_clean_image(image_url)
        if news_image:
            news_resized = news_image.resize((iw, ih), Image.LANCZOS)
            news_resized = ImageEnhance.Contrast(news_resized).enhance(1.1)
        else:
            # خلفية احتياطية احترافية
            news_resized = fast_gradient(
                iw, ih, p['bar_grad_end'], p['overlay_color'], vertical=True
            )
            bg_draw = ImageDraw.Draw(news_resized)
            dc = p['deco_color']
            for xi in range(0, iw, 80):
                for yi in range(0, ih, 80):
                    bg_draw.ellipse([xi - 2, yi - 2, xi + 2, yi + 2], fill=dc)
            lc = tuple(max(0, c - 20) for c in p['bar_grad_start'])
            for xi in range(-ih, iw, 60):
                bg_draw.line([(xi, 0), (xi + ih, ih)], fill=lc, width=1)
            for xi in range(0, iw + ih, 60):
                bg_draw.line([(xi, 0), (xi - ih, ih)], fill=lc, width=1)

        canvas.paste(news_resized, (ix, iy))
        draw = ImageDraw.Draw(canvas)

        # ===== حدود حول الصورة =====
        draw.rectangle(
            [ix - 2, iy - 2, ix + iw + 2, iy + ih + 2],
            outline=p['border2'], width=2
        )

        # ===== تعتيم تدريجي للنص =====
        overlay = Image.new('RGBA', (iw, ih), (0, 0, 0, 0))
        ov_draw = ImageDraw.Draw(overlay)
        overlay_h = ih // 2
        for i in range(overlay_h):
            alpha = int(200 * (i / overlay_h))
            ov_draw.line(
                [(0, ih - overlay_h + i), (iw, ih - overlay_h + i)],
                fill=(*p['overlay_color'], alpha)
            )
        canvas_rgba = canvas.convert('RGBA')
        overlay_full = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        overlay_full.paste(overlay, (ix, iy))
        canvas_rgba = Image.alpha_composite(canvas_rgba, overlay_full)
        canvas = canvas_rgba.convert('RGB')
        draw = ImageDraw.Draw(canvas)

        # ===== زخارف الزوايا =====
        corner_size = 22
        dc = p['deco_color']
        corners = [
            (inner + 4, inner + 4),
            (W - inner - 4 - corner_size, inner + 4),
            (inner + 4, H - inner - 4 - corner_size),
            (W - inner - 4 - corner_size, H - inner - 4 - corner_size),
        ]
        for cx, cy in corners:
            draw.rectangle([cx, cy, cx + corner_size, cy + corner_size], outline=dc, width=2)
            draw.line(
                [(cx + corner_size // 2, cy), (cx + corner_size // 2, cy + corner_size)],
                fill=dc, width=1
            )
            draw.line(
                [(cx, cy + corner_size // 2), (cx + corner_size, cy + corner_size // 2)],
                fill=dc, width=1
            )

        # ═══════════════════════════════════════════════
        #   الشريط العلوي: 🔴 خبر عاجل + شعار الصفحة
        # ═══════════════════════════════════════════════
        font_badge = get_font(30)
        font_logo = get_font(44)

        # شارة خبر عاجل (يسار)
        badge_y = (BAR - 50) // 2 + 5
        _draw_breaking_news_badge(draw, 40, badge_y, font_badge, p.get('accent', (200, 50, 50)))

        # شعار الصفحة (يمين)
        logo_radius = 32
        logo_cx = W - 70
        logo_cy = BAR // 2
        _draw_page_logo(draw, logo_cx, logo_cy, logo_radius, p, font_logo)

        # خط فاصل تحت الشريط العلوي
        draw.line(
            [(inner + 30, BAR - 1), (W - inner - 30, BAR - 1)],
            fill=p['deco_color'], width=1
        )

        # ═══════════════════════════════════════════════
        #             عنوان الخبر داخل الصورة
        # ═══════════════════════════════════════════════
        # بلا صورة: عنوان كبير في منتصف البطاقة (تصميم نصي)
        font_title = get_font(40 if news_image else 62)
        title_ar = ar(title)
        max_title_w = W - PAD * 4
        title_lines = wrap_text(title_ar, font_title, max_title_w, draw)
        max_lines = 3 if news_image else 5
        if len(title_lines) > max_lines:
            title_lines = title_lines[:max_lines]
            title_lines[-1] = title_lines[-1][:30] + '...'

        line_height = 56 if news_image else 88
        total_h = len(title_lines) * line_height
        title_y_start = (H - BAR - PAD - total_h - 20) if news_image else \
            (iy + (ih - total_h) // 2)

        # خط زخرفي فوق العنوان
        draw.line(
            [(ix + 100, title_y_start - 15), (W - ix - 100, title_y_start - 15)],
            fill=p['deco_color'], width=2
        )

        # رسم العنوان مع ظل
        title_y = title_y_start
        for line in title_lines:
            bbox = draw.textbbox((0, 0), line, font=font_title)
            tw = bbox[2] - bbox[0]
            tx = W // 2 - tw // 2
            # ظل مزدوج
            for dx, dy in [(-2, -2), (2, -2), (-2, 2), (2, 2)]:
                draw.text((tx + dx, title_y + dy), line, font=font_title, fill=(0, 0, 0))
            # نص أبيض ساطع
            draw.text((tx, title_y), line, font=font_title, fill=(255, 255, 255))
            title_y += line_height

        # ═══════════════════════════════════════════════
        #     الشريط السفلي: 📅 التاريخ + اسم الصفحة
        # ═══════════════════════════════════════════════
        font_date = get_font(26)
        font_page = get_font(38)

        # خط فاصل فوق الشريط السفلي
        draw.line(
            [(inner + 30, H - BAR + 1), (W - inner - 30, H - BAR + 1)],
            fill=p['deco_color'], width=1
        )

        # التاريخ بالعربي (يسار)
        date_str = ar(format_arabic_date())
        bbox = draw.textbbox((0, 0), date_str, font=font_date)
        date_h = bbox[3] - bbox[1]

        # أيقونة تقويم
        cal_size = 28
        cal_x = 40
        cal_y = H - BAR // 2 - cal_size // 2
        _draw_calendar_icon(draw, cal_x, cal_y, cal_size, p['bar_text'])

        # نص التاريخ
        date_x = cal_x + cal_size + 12
        _, date_y = _ink_origin(draw, date_str, font_date, 0, H - BAR / 2)
        draw.text((date_x - bbox[0], date_y), date_str, font=font_date, fill=p['bar_text'])

        # اسم الصفحة (يمين) مع توهج
        page_name_ar = ar(p['name'])
        bbox = draw.textbbox((0, 0), page_name_ar, font=font_page)
        pn_w = bbox[2] - bbox[0]
        pn_h = bbox[3] - bbox[1]

        pn_x, pn_y = _ink_origin(draw, page_name_ar, font_page, W - 50 - pn_w / 2, H - BAR / 2)

        # توهج
        for dx, dy in [(-2, -2), (2, -2), (-2, 2), (2, 2)]:
            draw.text((pn_x + dx, pn_y + dy), page_name_ar,
                      font=font_page, fill=p['glow'])
        # النص
        draw.text((pn_x, pn_y), page_name_ar,
                  font=font_page, fill=p['bar_text'])

        # خط مزخرف صغير بجانب الاسم
        draw.line(
            [(W - 50 - pn_w - 25, H - BAR // 2), (W - 50 - pn_w - 8, H - BAR // 2)],
            fill=p['deco_color'], width=2
        )

        return canvas

    except Exception as e:
        logger.error(f"خطأ في إنشاء الصورة: {e}")
        logger.debug(traceback.format_exc())
        return None


# =====================================================
# النشر على فيسبوك
# =====================================================
def post_via_postiz(p: Dict, caption: str, img_bytes: Optional[io.BytesIO]) -> bool:
    """نشر فوري على قناة فيسبوك في Postiz (رفع الصورة أولاً ثم إنشاء المنشور)."""
    headers = {'Authorization': POSTIZ_API_KEY}
    images = []
    if img_bytes is not None:
        r = requests.post(f'{POSTIZ_API_URL}/public/v1/upload', headers=headers,
                          files={'file': ('post.jpg', img_bytes, 'image/jpeg')},
                          timeout=FB_POST_TIMEOUT)
        if r.status_code not in (200, 201) or not r.json().get('path'):
            logger.warning(f"Postiz رفض رفع الصورة لـ {p['name']}: {r.status_code} - {r.text[:150]}")
            return False
        up = r.json()
        images = [{'id': str(up.get('id') or uuid.uuid4().hex[:8]), 'path': up['path']}]
    payload = {
        'type': 'now',
        'date': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z'),
        'shortLink': False,
        'tags': [],
        'posts': [{
            'integration': {'id': p['postiz_id']},
            'value': [{'content': caption, 'image': images}],
            'settings': {'__type': 'facebook'},
        }],
    }
    r = requests.post(f'{POSTIZ_API_URL}/public/v1/posts', json=payload,
                      headers=headers, timeout=FB_POST_TIMEOUT)
    if r.status_code in (200, 201):
        return True
    logger.warning(f"Postiz رفض النشر على {p['name']}: {r.status_code} - {r.text[:150]}")
    return False


def post_to_facebook(news: Dict, page_key: str) -> bool:
    """نشر خبر على صفحة فيسبوك (JPEG محسّن)، عبر Postiz إن كان مفعّلاً للصفحة."""
    try:
        p = PAGES_CONFIG[page_key]
        token = p['token']
        page_id = p['page_id']

        if uses_postiz(p):
            image = create_post_image(display_title(news), news.get('image_url', ''), p)
            img_bytes = None
            if image:
                img_bytes = io.BytesIO()
                image.save(img_bytes, format='JPEG', quality=IMAGE_QUALITY, optimize=True)
                img_bytes.seek(0)
            return post_via_postiz(p, build_caption(news, p), img_bytes)

        if not token:
            logger.debug(f"لا يوجد توكن لـ {page_key}")
            return False

        image = create_post_image(display_title(news), news.get('image_url', ''), p)

        if image:
            img_bytes = io.BytesIO()
            # JPEG بدل PNG: حجم أصغر بـ ~70%
            image.save(img_bytes, format='JPEG', quality=IMAGE_QUALITY, optimize=True)
            img_bytes.seek(0)

            resp = requests.post(
                f'https://graph.facebook.com/{FB_GRAPH_VERSION}/{page_id}/photos',
                files={'source': ('post.jpg', img_bytes, 'image/jpeg')},
                data={'caption': build_caption(news, p), 'access_token': token},
                timeout=FB_POST_TIMEOUT,
            )
        else:
            # fallback: نص فقط
            resp = requests.post(
                f'https://graph.facebook.com/{FB_GRAPH_VERSION}/{page_id}/feed',
                data={'message': build_caption(news, p), 'access_token': token},
                timeout=FB_POST_TIMEOUT,
            )

        if resp.status_code in (200, 201):
            return True

        logger.warning(
            f"فيسبوك رفض النشر على {page_key}: "
            f"{resp.status_code} - {resp.text[:150]}"
        )
        return False

    except requests.exceptions.Timeout:
        logger.warning(f"⏱️ timeout عند النشر على {page_key}")
        return False
    except requests.exceptions.RequestException as e:
        logger.warning(f"خطأ شبكة عند النشر على {page_key}: {e}")
        return False
    except Exception as e:
        logger.error(f"خطأ غير متوقع عند النشر على {page_key}: {e}")
        return False


def post_to_all_pages(news: Dict, pages: Optional[List[str]] = None) -> List[str]:
    """نشر على جميع الصفحات النشطة بالتوازي."""
    posted: List[str] = []

    active_pages = pages or [k for k, v in PAGES_CONFIG.items() if page_enabled(v)]
    if not active_pages:
        logger.error("❌ لا توجد صفحات بتوكنات صالحة!")
        return posted

    def post_one(key: str) -> Optional[str]:
        try:
            return key if post_to_facebook(news, key) else None
        except Exception as e:
            logger.debug(f"خطأ في post_one({key}): {e}")
            return None

    with ThreadPoolExecutor(max_workers=len(active_pages)) as executor:
        futures = {executor.submit(post_one, k): k for k in active_pages}
        try:
            for future in as_completed(futures, timeout=FB_POST_TIMEOUT * 2):
                try:
                    result = future.result(timeout=1)
                    if result:
                        posted.append(result)
                except Exception as e:
                    logger.debug(f"خطأ في future.result: {e}")
        except FuturesTimeoutError:
            logger.warning("⏱️ timeout في post_to_all_pages")
        except Exception as e:
            logger.warning(f"خطأ غير متوقع في post_to_all_pages: {e}")

    return posted


# =====================================================
# الريلز: فيديو عمودي 1080×1920 من الخبر + صوت يقرأ العنوان
# =====================================================
REEL_W, REEL_H = 1080, 1920


def _reel_last_at(page_key: str) -> float:
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute('SELECT last_at FROM reels WHERE page_key=?', (page_key,)).fetchone()
        conn.close()
        return float(row[0]) if row else 0.0
    except sqlite3.Error:
        return 0.0


def _reel_set_last_at(page_key: str, ts: float) -> None:
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('INSERT INTO reels (page_key, last_at) VALUES (?, ?) '
                     'ON CONFLICT(page_key) DO UPDATE SET last_at=excluded.last_at',
                     (page_key, ts))
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ في حفظ وقت الريل: {e}")


def _reel_count_24h(page_key: str, add: bool = False) -> int:
    """عدد ريلز الصفحة في آخر 24 ساعة (حد فيسبوك 30)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('CREATE TABLE IF NOT EXISTS reel_log (page_key TEXT, at REAL)')
        now = time.time()
        if add:
            conn.execute('INSERT INTO reel_log VALUES (?, ?)', (page_key, now))
        conn.execute('DELETE FROM reel_log WHERE at < ?', (now - 172800,))
        n = conn.execute('SELECT COUNT(*) FROM reel_log WHERE page_key=? AND at >= ?',
                         (page_key, now - 86400)).fetchone()[0]
        conn.commit()
        conn.close()
        return n
    except sqlite3.Error:
        return 0


def _pick_reel_news(page_key: str) -> Optional[Dict]:
    """أحدث خبر نُشر على هذه الصفحة مؤخراً ولم يتحول لريل بعد."""
    try:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(f'''
            SELECT id, title, url, image_url, summary
            FROM news
            WHERE posted=1
              AND (',' || IFNULL(posted_page, '') || ',') LIKE ?
              AND (',' || IFNULL(reel_pages, '') || ',') NOT LIKE ?
              AND posted_at >= datetime('now', '-{REEL_MAX_NEWS_AGE_HOURS} hours')
            ORDER BY id DESC
            LIMIT 1
        ''', (f'%,{page_key},%', f'%,{page_key},%')).fetchone()
        if not row:
            # لا خبر حديث على هذه الصفحة: أحدث خبر منشور لم يتحول لريل على أي صفحة
            row = conn.execute('''
                SELECT id, title, url, image_url, summary
                FROM news
                WHERE posted=1 AND IFNULL(reel_pages, '') = ''
                  AND posted_at >= datetime('now', '-6 hours')
                ORDER BY id DESC
                LIMIT 1
            ''').fetchone()
        conn.close()
        if row:
            return {'id': row[0], 'title': row[1], 'url': row[2] or '',
                    'image_url': row[3] or '', 'summary': row[4] or ''}
    except sqlite3.Error as e:
        logger.warning(f"خطأ في اختيار خبر الريل: {e}")
    return None


def _mark_reel_done(news_id: int, page_key: str) -> None:
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE news SET reel_pages = CASE WHEN IFNULL(reel_pages,'')='' "
                     "THEN ? ELSE reel_pages || ',' || ? END WHERE id=?",
                     (page_key, page_key, news_id))
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ في تعليم الريل: {e}")


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    """قص الصورة لتملأ w×h مع الحفاظ على النسبة."""
    return ImageOps.fit(img, (w, h), method=Image.LANCZOS, centering=(0.5, 0.4))


def _render_reel_layers(news: Dict, p: Dict, workdir: str) -> Optional[Dict]:
    """توليد طبقات الريل: خلفية، صورة الخبر، إطار الصفحة، العنوان."""
    photo = get_clean_image(news.get('image_url', ''))
    if photo is None:
        # بلا صورة نظيفة: خلفية بتصميم الصفحة (تدرج + نقاط زخرفية) حتى لا يتوقف الريل
        photo = fast_gradient(1200, 850, p['bar_grad_end'], p['overlay_color'], vertical=True)
        _d = ImageDraw.Draw(photo)
        for xi in range(0, 1200, 60):
            for yi in range(0, 850, 60):
                _d.ellipse([xi - 3, yi - 3, xi + 3, yi + 3], fill=p['deco_color'])
        _d.ellipse([450, 275, 750, 575], outline=p['deco_color'], width=6)
        _draw_page_logo(_d, 600, 425, 140, p, get_font(170))

    from PIL import ImageFilter

    # 1) خلفية: الصورة نفسها مكبّرة ومموّهة ومعتمة
    bg = _cover(photo, REEL_W, REEL_H).filter(ImageFilter.GaussianBlur(40))
    bg = ImageEnhance.Brightness(bg).enhance(0.45)
    bg_path = os.path.join(workdir, 'bg.png')
    bg.save(bg_path)

    # 2) صورة الخبر (ستتحرك بزوم بطيء) - عرض 1000 وارتفاع حسب النسبة
    pw = 1000
    ph = int(pw * photo.height / max(photo.width, 1))
    ph = max(560, min(ph, 820))
    ph -= ph % 2
    photo_path = os.path.join(workdir, 'photo.png')
    _cover(photo, pw * 2, ph * 2).save(photo_path)   # بدقة مضاعفة لزوم ناعم

    # أسطر العنوان أولاً لحساب توسيط (الصورة + العنوان) عمودياً
    f_title = get_font(62)
    _probe = ImageDraw.Draw(Image.new('RGBA', (10, 10)))
    lines = wrap_text(ar(display_title(news)), f_title, REEL_W - 140, _probe)
    if len(lines) > 4:
        lines = lines[:4]
        lines[-1] = lines[-1][:28] + '...'
    line_h = 92
    gap = 70
    content_h = ph + gap + line_h * len(lines)
    area_top, area_bottom = 200, 1520
    photo_y = area_top + max(0, (area_bottom - area_top - content_h) // 2)

    # 3) الإطار الثابت: الشريط العلوي (شارة عاجل + شعار) + إطار الصورة + الشريط السفلي
    chrome = Image.new('RGBA', (REEL_W, REEL_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(chrome)
    bar_h = 190
    top = fast_gradient(REEL_W, bar_h, p['bar_grad_start'], p['bar_grad_end'], vertical=True)
    chrome.paste(top, (0, 0))
    d.line([(40, bar_h - 2), (REEL_W - 40, bar_h - 2)], fill=p['deco_color'], width=3)
    _draw_breaking_news_badge(d, 50, 70, get_font(46), p['accent'])
    _draw_page_logo(d, REEL_W - 115, bar_h // 2 + 5, 62, p, get_font(66))
    # إطار حول صورة الخبر
    d.rectangle([40 - 4, photo_y - 4, 40 + pw + 3, photo_y + ph + 3],
                outline=p['border1'], width=4)
    # الشريط السفلي: اسم الصفحة + التاريخ (فوق منطقة أزرار الريلز)
    foot_y = 1560
    d.line([(120, foot_y - 20), (REEL_W - 120, foot_y - 20)], fill=p['deco_color'], width=2)
    name = ar(p['name'])
    f_name = get_font(56)
    d.text(_ink_origin(d, name, f_name, REEL_W / 2, foot_y + 30), name,
           font=f_name, fill=p['deco_color'])
    date_str = ar(format_arabic_date())
    f_date = get_font(34)
    d.text(_ink_origin(d, date_str, f_date, REEL_W / 2, foot_y + 100), date_str,
           font=f_date, fill=(235, 235, 235))
    chrome_path = os.path.join(workdir, 'chrome.png')
    chrome.save(chrome_path)

    # 4) العنوان (يظهر تدريجياً): أسطر كبيرة بخلفية شبه شفافة
    title_layer = Image.new('RGBA', (REEL_W, REEL_H), (0, 0, 0, 0))
    td = ImageDraw.Draw(title_layer)
    block_top = photo_y + ph + gap
    block_bottom = block_top + line_h * len(lines)
    td.rounded_rectangle([50, block_top - 30, REEL_W - 50, block_bottom + 20],
                         radius=28, fill=(0, 0, 0, 150))
    td.rectangle([REEL_W - 62, block_top - 10, REEL_W - 54, block_bottom],
                 fill=p['accent'] + (255,))
    y = block_top
    for line in lines:
        x, ty = _ink_origin(td, line, f_title, REEL_W / 2, y + line_h / 2 - 6)
        td.text((x + 3, ty + 3), line, font=f_title, fill=(0, 0, 0, 220))
        td.text((x, ty), line, font=f_title, fill=(255, 255, 255, 255))
        y += line_h
    title_path = os.path.join(workdir, 'title.png')
    title_layer.save(title_path)

    return {'bg': bg_path, 'photo': photo_path, 'chrome': chrome_path,
            'title': title_path, 'pw': pw, 'ph': ph, 'photo_y': photo_y}


_ARTICLE_JUNK = re.compile(
    r'(اقرأ أيضا|اقرأ أيضاً|اقرأ المزيد|تابعونا|تابعوا|اشترك|حقوق|جميع الحقوق|للمزيد|'
    r'شارك|انضم|تلغرام|تيليجرام|واتساب|فيسبوك|تويتر|يوتيوب|إعلان|http|www\.|©)'
)


_AR_STOP = {'في', 'من', 'على', 'إلى', 'الى', 'عن', 'مع', 'بعد', 'قبل', 'خلال', 'بين',
            'التي', 'الذي', 'هذا', 'هذه', 'ذلك', 'تلك', 'أن', 'ان', 'إن', 'كان', 'قد',
            'لا', 'ما', 'لم', 'لن', 'كما', 'حول', 'عبر', 'ضد', 'منذ', 'حتى', 'أو', 'او'}


def _norm_ar(text: str) -> str:
    text = re.sub(r'[أإآ]', 'ا', text).replace('ى', 'ي').replace('ة', 'ه')
    return re.sub(r'[\u064B-\u0652\u0640]', '', text)


def _key_words(text: str) -> set:
    words = re.findall(r'[\u0600-\u06FF]{3,}', _norm_ar(text))
    return {w for w in words if w not in _AR_STOP}


def _relevant(text: str, title: str) -> bool:
    """النص يخص نفس الخبر: يشترك مع العنوان في كلمتين مهمتين على الأقل."""
    tk = _key_words(title)
    if not tk:
        return False
    common = tk & _key_words(text)
    need = 3 if len(tk) >= 5 else 2
    return len(common) >= min(need, len(tk))


def fetch_article_text(url: str, title: str = '', max_chars: int = REEL_MAX_SPEECH_CHARS) -> str:
    """استخراج نص الخبر من صفحته لقراءته في الريل.

    يبدأ من أول فقرة تخص العنوان نفسه ويأخذ الفقرات التالية حتى max_chars.
    إن لم يجد متناً مناسباً يجرب وصف الصفحة (og:description). يعيد '' عند الفشل.
    """
    if not url:
        return ''
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
        if resp.status_code != 200:
            return ''
        soup = BeautifulSoup(resp.content, 'html.parser')
        meta_desc = ''
        for attrs in ({'property': 'og:description'}, {'name': 'description'}):
            tag = soup.find('meta', attrs=attrs)
            if tag and tag.get('content'):
                meta_desc = re.sub(r'\s+', ' ', tag['content']).strip()
                break
        for tag in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 'form']):
            tag.decompose()

        paras: List[str] = []
        for para in soup.find_all('p'):
            t = re.sub(r'\s+', ' ', para.get_text(' ', strip=True)).strip()
            arabic = len(re.findall(r'[\u0600-\u06FF]', t))
            if len(t) < 40 or arabic < len(t) * 0.5 or _ARTICLE_JUNK.search(t) or '@' in t:
                continue
            if t not in paras:
                paras.append(t)

        # أول فقرة تخص الخبر نفسه، ثم ما بعدها
        start_i = next((i for i, t in enumerate(paras) if _relevant(t, title)), None) \
            if title else (0 if paras else None)
        if start_i is not None:
            out: List[str] = []
            total = 0
            for t in paras[start_i:start_i + 8]:
                if total + len(t) > max_chars:
                    if not out:
                        cut = t[:max_chars]
                        end = max(cut.rfind('.'), cut.rfind('،'))
                        out.append(cut[:end + 1] if end > 100 else cut)
                    break
                out.append(t)
                total += len(t)
            if out:
                return ' '.join(out)

        if meta_desc and len(meta_desc) >= 60 and (not title or _relevant(meta_desc, title)):
            return meta_desc[:max_chars]
    except Exception as e:
        logger.debug(f"خطأ في fetch_article_text({url}): {e}")
    return ''


# ===== الهوك: أول 3 ثوانٍ باللهجة العراقية (دقيق وغير مضلل حسب سياسات الربح) =====
_HOOKS: List[Tuple[str, str]] = [
    (r'تعطيل|عطلة|الدوام', 'خبر يهم كل موظف وطالب، اسمعوه للآخر!'),
    (r'راتب|رواتب|المتقاعد|منحة|سلف', 'خبر يهم كل موظف ومتقاعد، ركزوا ويانا!'),
    (r'كهرباء|الطاقة|المولد', 'خبر الكهرباء اللي الكل ينتظره!'),
    (r'أمطار|الأمطار|الطقس|درجات الحرارة|عاصفة|غبار|الأنواء', 'انتبهوا للجو، هذا الخبر يهمكم!'),
    (r'مخدرات|تهريب', 'ضربة جديدة للمهربين، وهاي التفاصيل!'),
    (r'إرهاب|إحباط|القبض|اعتقال|ضبط', 'عملية أمنية جديدة، وهاي التفاصيل!'),
    (r'انتخاب|البرلمان|مجلس النواب|الحكومة|رئيس الوزراء|مجلس الوزراء', 'قرار جديد يخص العراقيين، اسمعوه!'),
    (r'نفط|الدولار|سعر|أسعار|الموازنة', 'خبر يخص جيبك، لا تفوته!'),
    (r'منتخب|مباراة|الدوري|كرة', 'جماهير الكرة، هذا الخبر إلكم!'),
]
_HOOK_DEFAULT = 'خبر جديد من العراق، اسمعوه للآخر!'
_CLOSERS = ('هذا هو الخبر، وإحنا وياكم أول بأول!',
            'وأي جديد بهالموضوع، نوصلكم بيه أول بأول!',
            'هذي كل التفاصيل، وإحنا وياكم بكل جديد!')


def make_hook(news: Dict) -> str:
    """جملة الهوك من موضوع الخبر (بلا مبالغة أو وعود كاذبة)."""
    title = news.get('title', '')
    hook = next((h for pat, h in _HOOKS if re.search(pat, title)), _HOOK_DEFAULT)
    return ('عاجل! ' + hook) if 'عاجل' in title else hook


# تنظيف النص للقراءة الصوتية: اختصارات، أشهر مزدوجة، رموز
_SPEECH_FIXES: List[Tuple[str, str]] = [
    (r'(\d)\s*كغم\b', r'\1 كيلوغرام'), (r'(\d)\s*كم\b', r'\1 كيلومتر'),
    (r'(\d)\s*%', r'\1 بالمئة'), (r'\bد\.ع\b', 'دينار عراقي'), (r'\$', ' دولار'),
    (r'(يناير|فبراير|مارس|أبريل|مايو|يونيو|يوليو|أغسطس|سبتمبر|أكتوبر|نوفمبر|ديسمبر)\s*/\s*', ''),
    (r'\s*/\s*', ' '), (r'[«»"“”]', ''), (r'\(\s*\)', ''), (r'\.{2,}', '،'),
    (r'\s+([،.!؟])', r'\1'), (r'\s{2,}', ' '),
]


def speech_clean(text: str) -> str:
    for pat, rep_ in _SPEECH_FIXES:
        text = re.sub(pat, rep_, text)
    return text.strip()


def _strip_title_echo(body: str, title: str) -> str:
    """حذف تكرار العنوان (أو جزئه بعد "..") من بداية المتن."""
    for t in [title] + [x.strip() for x in re.split(r'\.\.|:|،', title) if len(x.strip()) > 12]:
        nb, nt = _norm_ar(body[:len(t) + 5]), _norm_ar(t)
        if nt and nb.startswith(nt):
            body = body[len(t):].lstrip(' .،-:')
    return body


def build_reel_script(news: Dict) -> str:
    """نص القراءة: هوك + ختام باللهجة العراقية، والخبر نفسه بفصحى واضحة (كمذيع عراقي)."""
    ai_data = news.get('ai') or ai_rewrite(news)
    if ai_data and ai_data.get('reel_script'):
        return speech_clean(ai_data['reel_script'])[:REEL_MAX_SPEECH_CHARS + 300]
    title = news['title'].strip().rstrip('.')
    body = fetch_article_text(news.get('url', ''), title) or news.get('summary', '').strip()
    summary = news.get('summary', '').strip()
    if summary and len(summary) > len(body):
        body = summary
    body = _strip_title_echo(_BAIT_PATTERN.sub('', body), title)
    k = (news.get('id') or len(title)) % len(_CLOSERS)
    parts = [make_hook(news), speech_clean(title.replace('..', '،')) + '.']
    if body:
        parts.append(speech_clean(body))
    parts.append(_CLOSERS[k])
    return ' ... '.join(parts)


def _tts(text: str, out_path: str) -> bool:
    """قراءة النص بصوت عربي عراقي (edge-tts مجاني بلا مفتاح)."""
    try:
        import edge_tts
    except ImportError:
        logger.warning("⚠️ مكتبة edge-tts غير مثبتة، سيكون الريل بلا صوت")
        return False
    try:
        cues: List[Tuple[float, float, str]] = []

        async def _run():
            comm = edge_tts.Communicate(text, REEL_VOICE, rate=REEL_VOICE_RATE,
                                        pitch=REEL_VOICE_PITCH, volume=REEL_VOICE_VOLUME,
                                        boundary='SentenceBoundary')
            with open(out_path, 'wb') as f:
                async for chunk in comm.stream():
                    if chunk['type'] == 'audio':
                        f.write(chunk['data'])
                    elif chunk['type'] in ('SentenceBoundary', 'WordBoundary'):
                        st = chunk['offset'] / 1e7
                        cues.append((st, st + chunk['duration'] / 1e7, chunk['text']))

        asyncio.run(asyncio.wait_for(_run(), timeout=90))
        _tts.last_cues = cues
        return os.path.exists(out_path) and os.path.getsize(out_path) > 1000
    except Exception as e:
        logger.warning(f"⚠️ فشل توليد الصوت ({REEL_VOICE}): {e}")
        return False


_tts.last_cues = []


def _srt_time(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(int(t * 1000), 3600000)
    m, rem = divmod(rem, 60000)
    sec, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def build_srt(cues: List[Tuple[float, float, str]], delay: float, max_words: int = 7) -> str:
    """ترجمة مغلقة (SRT) من توقيتات الجمل: كل جملة تُقسم لمقاطع قصيرة متناسبة الوقت."""
    out, n = [], 0
    for start, end, sentence in cues:
        words = sentence.replace(' ... ', ' ').split()
        words = [w for w in words if w not in ('...', '…')]
        if not words:
            continue
        chunks = [words[i:i + max_words] for i in range(0, len(words), max_words)]
        total = sum(len(' '.join(c)) for c in chunks) or 1
        t = start
        for c in chunks:
            seg = (end - start) * len(' '.join(c)) / total
            n += 1
            out.append(f"{n}\n{_srt_time(t + delay)} --> {_srt_time(t + seg + delay)}\n{' '.join(c)}\n")
            t += seg
    return '\n'.join(out)


def _media_duration(path: str) -> float:
    try:
        out = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'csv=p=0', path], capture_output=True, text=True, timeout=20)
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def _make_stinger(out_path: str) -> bool:
    """نغمة تنبيه قصيرة لـ "خبر عاجل" (تُولَّد بـ ffmpeg، بلا ملفات خارجية)."""
    filt = (
        "[0]afade=t=out:st=0.10:d=0.05[a];[1]afade=t=out:st=0.10:d=0.05[b];"
        "[2]afade=t=out:st=0.25:d=0.20[c];"
        "[a][b][c]concat=n=3:v=0:a=1,volume=0.30,aformat=channel_layouts=stereo"
    )
    try:
        res = subprocess.run(
            ['ffmpeg', '-y', '-loglevel', 'error',
             '-f', 'lavfi', '-i', 'sine=frequency=880:duration=0.15',
             '-f', 'lavfi', '-i', 'sine=frequency=1175:duration=0.15',
             '-f', 'lavfi', '-i', 'sine=frequency=1760:duration=0.45',
             '-filter_complex', filt, '-ar', '44100', out_path],
            capture_output=True, text=True, timeout=30)
        return res.returncode == 0 and os.path.exists(out_path)
    except Exception:
        return False


def create_reel_video(news: Dict, page_key: str, out_path: str) -> bool:
    """توليد ملف MP4 للريل. يعيد True عند النجاح."""
    if not shutil.which('ffmpeg'):
        logger.warning("⚠️ ffmpeg غير مثبت، لا يمكن صنع الريل")
        return False
    p = PAGES_CONFIG[page_key]
    workdir = tempfile.mkdtemp(prefix='reel_')
    try:
        layers = _render_reel_layers(news, p, workdir)
        if not layers:
            logger.warning("⚠️ تعذّر تحميل صورة الخبر للريل")
            return False

        voice = os.path.join(workdir, 'voice.mp3')
        script = build_reel_script(news)
        has_voice = _tts(script, voice)
        voice_len = _media_duration(voice) if has_voice else 0.0
        stinger = os.path.join(workdir, 'stinger.wav')
        has_stinger = _make_stinger(stinger)
        voice_delay_ms = 900 if has_stinger else 400
        # ترجمة مغلقة (CC) بجانب الفيديو: فيسبوك ينصح بها لأداء أفضل
        srt_path = out_path + '.ar_AR.srt'
        if os.path.exists(srt_path):
            os.remove(srt_path)
        if has_voice and _tts.last_cues:
            with open(srt_path, 'w', encoding='utf-8') as f:
                f.write(build_srt(_tts.last_cues, voice_delay_ms / 1000))
        duration = max(7.0, min(voice_len + voice_delay_ms / 1000 + 1.2, float(REEL_MAX_SECONDS)))
        frames = int(duration * REEL_FPS)
        pw, ph, py = layers['pw'], layers['ph'], layers['photo_y']

        cmd = ['ffmpeg', '-y', '-loglevel', 'error',
               '-loop', '1', '-framerate', str(REEL_FPS), '-t', f'{duration}', '-i', layers['bg'],
               '-loop', '1', '-framerate', str(REEL_FPS), '-t', f'{duration}', '-i', layers['photo'],
               '-loop', '1', '-framerate', str(REEL_FPS), '-t', f'{duration}', '-i', layers['chrome'],
               '-loop', '1', '-framerate', str(REEL_FPS), '-t', f'{duration}', '-i', layers['title']]
        if has_voice:
            cmd += ['-i', voice]
        else:
            cmd += ['-f', 'lavfi', '-t', f'{duration}', '-i', 'anullsrc=r=44100:cl=stereo']
        if has_stinger:
            cmd += ['-i', stinger]

        filt = (
            # زوم بطيء على صورة الخبر (Ken Burns)
            f"[1:v]zoompan=z='1+0.12*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={pw}x{ph}:fps={REEL_FPS}[ph];"
            f"[0:v][ph]overlay=40:{py}[a];"
            f"[a][2:v]overlay=0:0[b];"
            # العنوان ظاهر من أول إطار: فيسبوك يأخذ غلاف الريل من بداية الفيديو
            f"[b][3:v]overlay=0:0,format=yuv420p[v];"
            + (
                # نغمة "عاجل" في البداية ثم الصوت
                f"[4:a]aresample=44100,aformat=channel_layouts=stereo,"
                f"adelay={voice_delay_ms}:all=1,apad[vo];"
                f"[5:a]aresample=44100,aformat=channel_layouts=stereo,apad[st];"
                f"[st][vo]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[aud]"
                if has_stinger else
                f"[4:a]adelay={voice_delay_ms}:all=1,apad,aresample=44100[aud]"
            )
        )
        cmd += ['-filter_complex', filt, '-map', '[v]', '-map', '[aud]',
                '-t', f'{duration}', '-r', str(REEL_FPS),
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '22', '-pix_fmt', 'yuv420p',
                '-c:a', 'aac', '-b:a', '128k', '-ac', '2',
                '-movflags', '+faststart', out_path]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0 or not os.path.exists(out_path):
            logger.warning(f"⚠️ فشل ffmpeg: {res.stderr[-300:]}")
            return False
        logger.info(f"🎬 ريل جاهز: {duration:.1f} ثانية | صوت: {'نعم' if has_voice else 'لا'} | "
                    f"{os.path.getsize(out_path) // 1024} KB")
        return True
    except Exception as e:
        logger.warning(f"⚠️ خطأ في صنع الريل: {e}")
        logger.debug(traceback.format_exc())
        return False
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def post_reel_to_facebook(video_path: str, caption: str, page_key: str) -> bool:
    """نشر فيديو كريل على صفحة فيسبوك (رفع على 3 مراحل حسب Reels API)."""
    p = PAGES_CONFIG[page_key]
    token, page_id = p['token'], p['page_id']
    base = f'https://graph.facebook.com/{FB_GRAPH_VERSION}/{page_id}/video_reels'
    try:
        # 1) بدء الرفع
        r = requests.post(base, data={'upload_phase': 'start', 'access_token': token},
                          timeout=FB_POST_TIMEOUT)
        if r.status_code != 200 or 'video_id' not in r.json():
            logger.warning(f"فيسبوك رفض بدء رفع الريل على {page_key}: {r.text[:200]}")
            return False
        video_id = r.json()['video_id']
        upload_url = r.json().get('upload_url') or \
            f'https://rupload.facebook.com/video-upload/{FB_GRAPH_VERSION}/{video_id}'

        # 2) رفع الملف
        size = os.path.getsize(video_path)
        with open(video_path, 'rb') as f:
            r = requests.post(upload_url, data=f, timeout=180, headers={
                'Authorization': f'OAuth {token}',
                'offset': '0',
                'file_size': str(size),
            })
        if r.status_code != 200 or not r.json().get('success'):
            logger.warning(f"فشل رفع ملف الريل على {page_key}: {r.text[:200]}")
            return False

        # 3) إنهاء ونشر
        r = requests.post(base, data={
            'upload_phase': 'finish', 'video_id': video_id, 'video_state': 'PUBLISHED',
            'description': caption, 'access_token': token,
        }, timeout=FB_POST_TIMEOUT)
        if r.status_code == 200 and r.json().get('success'):
            logger.info(f"🎬✅ نُشر ريل على {page_key} (video_id={video_id})")
            _upload_captions(video_id, video_path + '.ar_AR.srt', token, page_key)
            return True
        logger.warning(f"فيسبوك رفض نشر الريل على {page_key}: {r.text[:200]}")
        return False
    except requests.exceptions.RequestException as e:
        logger.warning(f"خطأ شبكة عند نشر الريل على {page_key}: {e}")
        return False
    except ValueError:
        logger.warning(f"رد غير متوقع من فيسبوك عند نشر الريل على {page_key}")
        return False


def _upload_captions(video_id: str, srt_path: str, token: str, page_key: str) -> None:
    """رفع الترجمة المغلقة العربية للريل (لا يُفشل النشر إن تعذر)."""
    if not os.path.exists(srt_path) or os.path.getsize(srt_path) < 20:
        return
    try:
        with open(srt_path, 'rb') as f:
            r = requests.post(
                f'https://graph.facebook.com/{FB_GRAPH_VERSION}/{video_id}/captions',
                files={'captions_file': ('captions.ar_AR.srt', f, 'application/octet-stream')},
                data={'default_locale': 'ar_AR', 'access_token': token}, timeout=FB_POST_TIMEOUT)
        if r.status_code == 200 and r.json().get('success'):
            logger.info(f"💬 أُضيفت الترجمة المغلقة لريل {page_key}")
        else:
            logger.warning(f"تعذر رفع الترجمة لريل {page_key}: {r.text[:150]}")
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.warning(f"تعذر رفع الترجمة لريل {page_key}: {e}")


def maybe_post_reels(active_pages: List[str]) -> int:
    """ريل واحد لكل صفحة إذا مرّ REEL_INTERVAL_MINUTES منذ آخر ريل. يعيد عدد الريلز المنشورة."""
    if not REELS_ENABLED:
        return 0
    posted = 0
    now = time.time()
    for key in active_pages:
        if _shutdown_requested:
            break
        if not PAGES_CONFIG[key].get('token'):
            continue   # الريلز عبر Graph API فقط (تحتاج توكن الصفحة)
        if now - _reel_last_at(key) < REEL_INTERVAL_MINUTES * 60:
            continue
        if _reel_count_24h(key) >= REEL_DAILY_LIMIT:
            logger.info(f"🎬 {key}: وصل حد فيسبوك اليومي للريلز ({REEL_DAILY_LIMIT})")
            continue
        news = _pick_reel_news(key)
        if not news:
            logger.info(f"🎬 لا يوجد خبر حديث لريل {key}")
            continue
        logger.info(f"🎬 صنع ريل لـ {key}: {news['title'][:50]}...")
        _mark_reel_done(news['id'], key)   # لا نعيد المحاولة بنفس الخبر إن فشل
        ai_data = ai_rewrite(news)
        if ai_data and not ai_data.get('safe', True):
            logger.info(f"🚫 تخطي ريل غير مناسب للربح: {news['title'][:50]}")
            continue
        with tempfile.TemporaryDirectory(prefix='reelout_') as tmp:
            video = os.path.join(tmp, 'reel.mp4')
            ok = create_reel_video(news, key, video) and \
                post_reel_to_facebook(video, build_reel_caption(news, PAGES_CONFIG[key]), key)
        if ok:
            posted += 1
            _reel_set_last_at(key, time.time())
            _reel_count_24h(key, add=True)
        else:
            # إعادة المحاولة بخبر آخر بعد 15 دقيقة
            _reel_set_last_at(key, time.time() - max(0, REEL_INTERVAL_MINUTES - 15) * 60)
    return posted


# =====================================================
# تحليل المعطيات من سطر الأوامر
# =====================================================
def _parse_args() -> argparse.Namespace:
    """تحليل خيارات سطر الأوامر."""
    parser = argparse.ArgumentParser(
        description='نظام نشر الأخبار التلقائي على فيسبوك (v25)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
أمثلة:
  %(prog)s                              # حلقة لا نهائية (VPS / PythonAnywhere)
  %(prog)s --once                       # دورة واحدة وخروج (GitHub Actions)
  %(prog)s --once --max-posts 5         # حد أقصى 5 منشورات في الدورة
  %(prog)s --verify-sources             # فحص المصادر فقط بدون نشر
        '''.strip(),
    )
    parser.add_argument(
        '--once',
        action='store_true',
        help='تنفيذ دورة واحدة وخروج (مثالي لـ GitHub Actions)'
    )
    parser.add_argument(
        '--max-posts',
        type=int,
        default=2,
        metavar='N',
        help='عدد المنشورات لكل صفحة في وضع --once (افتراضي: 2)'
    )
    parser.add_argument(
        '--verify-sources',
        action='store_true',
        help='فحص جميع مصادر الأخبار بدون نشر'
    )
    return parser.parse_args()


# =====================================================
# وضع فحص المصادر (--verify-sources)
# =====================================================
def _verify_sources_mode() -> int:
    """فحص جميع مصادر الأخبار وعرض حالة كل منها."""
    logger.info("🔍 وضع فحص المصادر - لن يتم النشر")
    logger.info("-" * 60)

    results: List[Tuple[str, bool, int, str]] = []

    def check_source(url: str) -> Tuple[str, bool, int, str]:
        try:
            resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers=REQUEST_HEADERS)
            if resp.status_code != 200:
                return (url, False, 0, f"HTTP {resp.status_code}")
            feed = feedparser.parse(resp.content)
            total = len(feed.entries)
            iraq_count = sum(
                1 for e in feed.entries
                if is_iraq_news(e.get('title', '') + ' ' + e.get('summary', ''))
            )
            return (url, True, iraq_count, f"{iraq_count}/{total} عراقية")
        except requests.exceptions.Timeout:
            return (url, False, 0, "timeout")
        except Exception as e:
            return (url, False, 0, str(e)[:50])

    with ThreadPoolExecutor(max_workers=len(NEWS_SOURCES)) as executor:
        futures = [executor.submit(check_source, src) for src in NEWS_SOURCES]
        for future in as_completed(futures, timeout=REQUEST_TIMEOUT * 3):
            try:
                results.append(future.result(timeout=1))
            except Exception as e:
                logger.debug(f"خطأ في فحص: {e}")

    # ترتيب حسب النجاح
    results.sort(key=lambda x: (not x[1], -x[2]))

    working = sum(1 for r in results if r[1])
    total_iraq = sum(r[2] for r in results if r[1])

    logger.info(f"\n📊 النتيجة: {working}/{len(NEWS_SOURCES)} مصدر يعمل | "
                f"{total_iraq} خبر عراقي مرشّح\n")

    for url, ok, count, msg in results:
        status = "✅" if ok else "❌"
        short_url = url.replace('https://', '').replace('http://', '')[:50]
        logger.info(f"  {status} {short_url:55} → {msg}")

    return 0 if working > 0 else 1


# =====================================================
# وضع الدورة الواحدة (--once لـ GitHub Actions)
# =====================================================
def check_page_tokens(pages: List[str]) -> Tuple[List[str], List[str]]:
    """فحص توكن كل صفحة عبر Graph API.

    يعيد (صفحات صالحة، صفحات توكنها منتهي/ملغى). خطأ الشبكة لا يُعتبر توكناً
    منتهياً (حتى لا تتوقف الصفحات بسبب انقطاع مؤقت).
    """
    valid: List[str] = []
    invalid: List[str] = []
    for key in pages:
        p = PAGES_CONFIG[key]
        if uses_postiz(p):
            valid.append(key)   # النشر عبر Postiz: هو من يدير ربط الصفحة
            continue
        try:
            resp = requests.get(
                f"https://graph.facebook.com/{FB_GRAPH_VERSION}/{p['page_id']}",
                params={'fields': 'id,name', 'access_token': p['token']},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code == 200:
                valid.append(key)
                continue
            try:
                err = resp.json().get('error', {})
            except ValueError:
                err = {}
            logger.error(
                f"❌ توكن صفحة {p['name']} ({key}) لا يعمل: "
                f"{err.get('message', resp.text[:150])}"
            )
            invalid.append(key)
        except requests.exceptions.RequestException as e:
            logger.warning(f"⚠️ تعذّر فحص توكن {key} (سيُستخدم كما هو): {e}")
            valid.append(key)
    return valid, invalid


# =====================================================
# قناة تلگرام (اختياري): كل خبر ينتشر على فيسبوك ينرسل للقناة هم
# =====================================================
# فعّلها بسر TELEGRAM_BOT_TOKEN (من @BotFather) والبوت لازم يكون مشرف بالقناة.
# TELEGRAM_CHANNEL = معرّف القناة (افتراضياً @maxpro511).
TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_CHANNEL = os.environ.get('TELEGRAM_CHANNEL', '').strip() or '@maxpro511'
TELEGRAM_MAX_PER_RUN = _env_int('TELEGRAM_MAX_PER_RUN', 8)
TG_CONFIG: Dict = {
    'name': os.environ.get('TELEGRAM_NAME', '').strip() or 'اخبار العراق العاجلة',
    'logo_letter': 'ع',
    'bar_grad_start': (170,  20,  30),
    'bar_grad_end':   ( 90,   8,  14),
    'bar_text':       (255, 255, 255),
    'border1':        (220,  45,  55),
    'border2':        (120,  15,  20),
    'glow':           (255, 120, 120),
    'overlay_color':  ( 10,   0,   0),
    'deco_color':     (255,  90,  90),
    'accent':         (200,  30,  40),
}


def telegram_enabled() -> bool:
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL)


def post_to_telegram(news: Dict) -> bool:
    """إرسال خبر للقناة: صورة بتصميم القناة + نص (التعليق بحد 1024 حرف حسب تلگرام)."""
    api = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}'
    caption = build_caption(news, TG_CONFIG)
    try:
        image = create_post_image(display_title(news), news.get('image_url', ''), TG_CONFIG)
        if image:
            buf = io.BytesIO()
            image.save(buf, format='JPEG', quality=IMAGE_QUALITY, optimize=True)
            buf.seek(0)
            short = caption if len(caption) <= 1024 else caption[:1020].rsplit(' ', 1)[0] + ' …'
            r = requests.post(f'{api}/sendPhoto', data={'chat_id': TELEGRAM_CHANNEL, 'caption': short},
                              files={'photo': ('news.jpg', buf, 'image/jpeg')}, timeout=FB_POST_TIMEOUT)
        else:
            r = requests.post(f'{api}/sendMessage', data={'chat_id': TELEGRAM_CHANNEL, 'text': caption[:4000],
                              'disable_web_page_preview': 'true'}, timeout=FB_POST_TIMEOUT)
        if r.status_code == 200 and r.json().get('ok'):
            return True
        logger.warning(f"تلگرام رفض الإرسال: {r.status_code} - {r.text[:200]}")
        if r.status_code == 429:
            time.sleep(min(30, int((r.json().get('parameters') or {}).get('retry_after', 5))))
    except Exception as e:
        logger.warning(f"خطأ بإرسال تلگرام: {e}")
    return False


def telegram_round() -> int:
    """يرسل للقناة الأخبار اللي انتشرت على فيسبوك آخر 3 ساعات وبعدها ما انرسلت."""
    if not telegram_enabled():
        return 0
    sent = 0
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT id, title, url, image_url, retry_count, summary, ai_json FROM news "
            "WHERE posted=1 AND IFNULL(tg_sent,'')='' AND posted_at >= datetime('now','-3 hours') "
            "ORDER BY id ASC LIMIT ?", (TELEGRAM_MAX_PER_RUN,)).fetchall()
        for row in rows:
            if _shutdown_requested:
                break
            news = {'id': row[0], 'title': row[1], 'url': row[2] or '', 'image_url': row[3] or '',
                    'retry_count': row[4], 'summary': row[5] or ''}
            if row[6]:
                try:
                    news['ai'] = json.loads(row[6])
                except ValueError:
                    pass
            ok = post_to_telegram(news)
            # ينعلّم حتى لو فشل مرتين، حتى ما يعلگ ويكرر نفس الخبر
            conn.execute("UPDATE news SET tg_sent=? WHERE id=?", ('1' if ok else 'fail', news['id']))
            conn.commit()
            if ok:
                sent += 1
                time.sleep(3)
        conn.close()
    except sqlite3.Error as e:
        logger.warning(f"خطأ قاعدة بيانات بتلگرام: {e}")
    if sent:
        logger.info(f"📨 تلگرام: انرسل {sent} خبر إلى {TELEGRAM_CHANNEL}")
    return sent


def _post_news_to(news: Dict, pages: List[str]) -> List[str]:
    """نشر خبر واحد على صفحات محددة وتحديث قاعدة البيانات."""
    title_short = news['title'][:50]
    logger.info(f"📝 نشر على {', '.join(pages)}: {title_short}... "
                f"(محاولة {news['retry_count'] + 1})")
    posted: List[str] = []
    ai_data = ai_rewrite(news)
    if ai_data and not ai_data.get('safe', True):
        logger.info(f"🚫 تخطي خبر غير مناسب للربح ({ai_data.get('reason', '')[:60]}): {title_short}")
        _skip_news(news['id'])
        return posted
    if len(pages) == 1:
        if post_to_facebook(news, pages[0]):
            posted = pages[:]
    else:
        posted = post_to_all_pages(news, pages)

    if posted:
        mark_posted(news['id'], ','.join(posted))
        logger.info(f"✅ نُشر على {len(posted)}/{len(pages)} ({', '.join(posted)})")
    else:
        new_retry = increment_retry(news['id'])
        if new_retry >= MAX_RETRIES_PER_NEWS:
            logger.warning(f"⚠️ تخطي الخبر بعد {MAX_RETRIES_PER_NEWS} محاولات")
        else:
            logger.info(f"🔄 سيُعاد لاحقاً (محاولة {new_retry})")
    return posted


def _fair_order(pages: List[str]) -> List[str]:
    """الصفحة الأقل نشراً في آخر 24 ساعة أولاً، حتى لا تستأثر الأولى بالأخبار القليلة."""
    try:
        conn = sqlite3.connect(DB_PATH)
        counts = {}
        for pg in pages:
            counts[pg] = conn.execute(
                "SELECT COUNT(*) FROM news WHERE posted=1 AND posted_at >= datetime('now', '-24 hours') "
                "AND (',' || IFNULL(posted_page, '') || ',') LIKE ?", (f'%,{pg},%',)).fetchone()[0]
        conn.close()
        return sorted(pages, key=lambda pg: counts[pg])
    except sqlite3.Error:
        return list(pages)


def publish_round(active_pages: List[str], page_order: Optional[List[str]] = None) -> Tuple[int, int, bool]:
    """جولة نشر واحدة.

    distribute: كل صفحة تأخذ خبراً مختلفاً. same: خبر واحد على كل الصفحات.
    يعيد (عدد المنشورات الناجحة، عدد الفشل، هل نفدت الأخبار).
    """
    ok = failed = 0
    if POST_MODE == 'same':
        news = get_unposted()
        if not news:
            return 0, 0, True
        if _post_news_to(news, active_pages):
            ok += 1
        else:
            failed += 1
        return ok, failed, False

    for page in (page_order or _fair_order(active_pages)):
        if _shutdown_requested:
            break
        news = get_unposted()
        if not news:
            return ok, failed, True
        if _post_news_to(news, [page]):
            ok += 1
        else:
            failed += 1
    return ok, failed, False


def _fetch_and_store() -> None:
    try:
        news_list = fetch_news()
        new_count = sum(
            1 for n in news_list
            if save_news(n['title'], n['url'], n.get('image_url', ''), n.get('summary', ''))
        )
        logger.info(f"📰 جلب {new_count} خبر جديد من {len(news_list)} مرشّح")
    except Exception as e:
        logger.error(f"خطأ في جلب الأخبار: {e}")


def _once_mode(max_posts: int, active_pages: List[str]) -> int:
    """دورة واحدة ثم خروج (GitHub Actions).

    max_posts = عدد المنشورات لكل صفحة في هذا التشغيل.
    """
    logger.info(f"🔄 وضع الدورة الواحدة - حتى {max_posts} منشور لكل صفحة "
                f"(وضع النشر: {POST_MODE})")
    start_time = time.time()
    _fetch_and_store()

    post_count = fail_count = 0
    for r in range(max_posts):
        if _shutdown_requested:
            break
        if r > 0 and ONCE_POST_GAP_SECONDS > 0:
            _interruptible_sleep(ONCE_POST_GAP_SECONDS)
        ok, failed, exhausted = publish_round(active_pages)
        post_count += ok
        fail_count += failed
        if exhausted:
            logger.info("✓ لا توجد أخبار جديدة أخرى للنشر")
            break
        if ok == 0 and failed > 0:
            logger.warning("⚠️ فشل النشر في هذه الجولة، التوقف حتى التشغيل القادم")
            break

    if not _shutdown_requested:
        try:
            telegram_round()
        except Exception as e:
            logger.warning(f"خطأ في تلگرام: {e}")

    reel_count = 0
    if not _shutdown_requested:
        try:
            reel_count = maybe_post_reels(active_pages)
        except Exception as e:
            logger.warning(f"خطأ في الريلز: {e}")

    try:
        deleted = cleanup_old()
        if deleted > 0:
            logger.info(f"🧹 حُذف {deleted} خبر قديم")
    except Exception as e:
        logger.debug(f"خطأ في التنظيف: {e}")

    elapsed = time.time() - start_time
    logger.info("=" * 60)
    logger.info(f"📊 ملخص الدورة: {post_count} منشور | {reel_count} ريل | "
                f"{fail_count} فشل | {elapsed:.1f} ثانية")
    logger.info("=" * 60)
    return 0


def _continuous_mode(active_pages: List[str]) -> int:
    """الحلقة المستمرة (VPS): منشور كل MIN_POST_INTERVAL_SECONDS بالتناوب بين الصفحات."""
    fetch_counter = FETCH_INTERVAL_CYCLES  # جلب فوري عند البدء
    cleanup_counter = 0
    post_count = 0
    page_idx = 0
    last_post_time = 0.0
    start_time = time.time()

    while not _shutdown_requested:
        try:
            loop_start = time.time()

            fetch_counter += 1
            if fetch_counter >= FETCH_INTERVAL_CYCLES:
                fetch_counter = 0
                _fetch_and_store()

            if time.time() - last_post_time >= MIN_POST_INTERVAL_SECONDS:
                if POST_MODE == 'same':
                    order = None
                else:
                    order = [active_pages[page_idx % len(active_pages)]]
                ok, failed, exhausted = publish_round(active_pages, order)
                if ok or failed:
                    last_post_time = time.time()
                    page_idx += 1
                    post_count += ok

            try:
                maybe_post_reels(active_pages)
            except Exception as e:
                logger.warning(f"خطأ في الريلز: {e}")

            cleanup_counter += 1
            if cleanup_counter >= CLEANUP_INTERVAL_CYCLES:
                cleanup_counter = 0
                try:
                    deleted = cleanup_old()
                    elapsed_min = (time.time() - start_time) / 60
                    logger.info(f"🧹 حُذف {deleted} | تشغيل: {elapsed_min:.0f}د | "
                                f"منشورات: {post_count}")
                except Exception as e:
                    logger.debug(f"خطأ في التنظيف: {e}")

            wait = max(0.0, LOOP_DELAY_SECONDS - (time.time() - loop_start))
            if wait > 0:
                _interruptible_sleep(wait)

        except Exception as e:
            logger.error(f"خطأ غير متوقع في الحلقة: {e}")
            logger.debug(traceback.format_exc())
            time.sleep(5)

    elapsed_min = (time.time() - start_time) / 60
    logger.info("=" * 60)
    logger.info("⏹️ توقف النظام بنجاح")
    logger.info(f"📊 الإحصائيات: {post_count} منشور في {elapsed_min:.0f} دقيقة")
    logger.info("=" * 60)
    return 0


# =====================================================
# الدالة الرئيسية - dispatcher
# =====================================================
def _daily_alert_due(key: str) -> bool:
    """True مرة واحدة كل 24 ساعة: حتى لا يصل بريد فشل من GitHub مع كل تشغيل."""
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute('CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)')
        row = conn.execute('SELECT v FROM kv WHERE k=?', (key,)).fetchone()
        now = time.time()
        due = not row or now - float(row[0]) >= 86400
        if due:
            conn.execute('INSERT OR REPLACE INTO kv VALUES (?, ?)', (key, str(now)))
            conn.commit()
        conn.close()
        return due
    except (sqlite3.Error, ValueError):
        return True


def main() -> int:
    args = _parse_args()

    # Banner
    logger.info("=" * 60)
    logger.info("🚀 نظام نشر الأخبار - النسخة 25 (GitHub Actions Ready)")
    if args.once:
        logger.info("📌 وضع: دورة واحدة (--once)")
    elif args.verify_sources:
        logger.info("📌 وضع: فحص المصادر (--verify-sources)")
    else:
        logger.info("📌 وضع: حلقة مستمرة (افتراضي)")
    logger.info(f"📰 المصادر: {len(NEWS_SOURCES)} مصدر إخباري")
    logger.info("=" * 60)

    # تسجيل معالجات الإشارات
    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)

    # وضع فحص المصادر - لا يحتاج DB أو توكنات
    if args.verify_sources:
        return _verify_sources_mode()

    # تهيئة قاعدة البيانات
    db_ready = False
    for attempt in range(1, MAX_DB_INIT_ATTEMPTS + 1):
        if init_db():
            db_ready = True
            break
        logger.warning(f"⚠️ محاولة init_db {attempt}/{MAX_DB_INIT_ATTEMPTS}")
        if attempt < MAX_DB_INIT_ATTEMPTS:
            time.sleep(3)
    if not db_ready:
        logger.error("❌ فشلت تهيئة قاعدة البيانات، إيقاف")
        return 1

    # التحقق من توكنات الصفحات
    active_pages = [k for k, v in PAGES_CONFIG.items() if page_enabled(v)]
    if not active_pages:
        logger.error("❌ لا توجد توكنات صالحة في متغيرات البيئة!")
        logger.error("   اضبط واحد على الأقل من:")
        logger.error("   PAGE_SALSSAL, PAGE_CHAI, PAGE_TABOGA, PAGE_TEIN")
        logger.error("   أو POSTIZ_API_KEY مع POSTIZ_SALSSAL/POSTIZ_CHAI/...")
        return 1
    active_pages, expired_pages = check_page_tokens(active_pages)
    if expired_pages:
        logger.error("=" * 60)
        logger.error(f"🔑 توكنات منتهية أو ملغاة: {', '.join(expired_pages)}")
        logger.error("   حدّث أسرار GitHub (PAGE_...) لهذه الصفحات بتوكنات جديدة")
        logger.error("=" * 60)
    if not active_pages:
        logger.error("❌ لا توجد أي صفحة بتوكن صالح، إيقاف")
        return 1
    logger.info(f"📋 صفحات مفعّلة ({len(active_pages)}): {', '.join(active_pages)}")
    logger.info(f"⏰ بدء التشغيل: {datetime.now():%Y-%m-%d %H:%M:%S}")

    # التشغيل بالوضع المطلوب
    if args.once:
        rc = _once_mode(args.max_posts, active_pages)
        # فشل التشغيل عمداً عند وجود توكن منتهٍ حتى يرسل GitHub تنبيهاً بالبريد
        return 1 if (expired_pages and _daily_alert_due('token_alert')) else rc
    else:
        return _continuous_mode(active_pages)


if __name__ == '__main__':
    sys.exit(main())
