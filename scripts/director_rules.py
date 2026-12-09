"""Director style parameter library, E01-E15 context mapping, FACS AU dictionary,
character visual diversity anti-cloning matrix, and 5-panel scene grid templates.

Absorbed and adapted from manju-laoli's director / asset / combat / FACS rulebooks
for Short-Drama Forge Stages 7, 8, 11, and 12.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# 1. Director Style Parameter Library (11-slot parameterized style presets)
# ---------------------------------------------------------------------------

DIRECTOR_STYLE_LIBRARY: Dict[str, Dict[str, Any]] = {
    "xu_ke": {
        "id": "xu_ke",
        "name": "徐克（武侠史诗 · 新派视效）",
        "genres": ["xuanhuan", "action", "wuxia"],
        "ai_readiness": "B",
        "summary": "高反差硬光 + 冷蓝主调 + 广角低机位 + 体积雾 + 凌厉升格与实体化法术",
        "slots": {
            "imaging_base": "数字高动态范围采集，硬边高光滚降，无胶片颗粒，全片无塑胶感",
            "anatomy_proportions": "7~8头身，面部棱角分明，眉眼锐利，衣袍宽大有垂坠感",
            "lighting_contrast": "光比区间：[1:6, 1:10]，暗部保留细节，禁止均匀柔光",
            "color_proposition": "主调冷蓝，暖金仅作锋口/边缘点缀；饱和度区间：[中, 高]；肤色不被冷调洗白",
            "air_medium": "体积雾弥漫（≤2层），断层尘埃可见光柱，远景有大气透视衰减",
            "optics_lens": "广角区间：[21mm, 28mm]为主，轻微桶形畸变，浅景深仅特写允许",
            "material_response": "金属冷硬高光、绸缎垂坠、皮革磨损毛边；兵器交锋后留受损毛刺",
            "motion_rhythm": "升格区间：[60fps, 120fps]慢镜与快切交替，动势连贯不切碎，打斗顿帧2~3帧",
            "vfx_language": "实体化法术（可被兵器阻挡），粒子密度高且有重量感与笔触拖尾",
            "ref_declaration": "只参考脸型特征、发型轮廓、服装形制，不参考原镜头构图与二维笔触",
            "targeted_bans": "禁塑料感三渲二、禁游戏CG均匀打光、禁柔光美颜、禁Q版变形",
        },
        "ranges": {"contrast_min": 6, "contrast_max": 10, "lens_min_mm": 21, "lens_max_mm": 28},
        "writing_constraints": [
            "升格慢镜写具体帧率：'升格120fps拍摄，动作减缓至1/4速'，不写空泛'慢动作'",
            "体积雾写具体形态：'体积雾密度中等，光柱可见，人物轮廓被雾轻微柔化'",
        ],
    },
    "wong_kar_wai": {
        "id": "wong_kar_wai",
        "name": "王家卫（抽帧暧昧 · 都市情绪）",
        "genres": ["drama", "romance", "suspense"],
        "ai_readiness": "B",
        "summary": "抽帧残影 + 霓虹暖黄交错 + 窄空间贴身手持 + 前景遮挡 + 慢门拖影",
        "slots": {
            "imaging_base": "胶片颗粒可见且均匀（颗粒强度区间：[中, 高]），高光溢出柔化，暗部不死黑",
            "anatomy_proportions": "6.5~7.5头身，面部柔和有结构，真人质感不锐化，发丝带轻微运动拖影",
            "lighting_contrast": "光比区间：[1:4, 1:7]，大面积暗部配合局部强光斑，禁止全画面平均亮度",
            "color_proposition": "主调区间：[暖黄, 霓虹]——钨丝灯暖黄与霓虹青绿/洋红交错；饱和度区间：[高, 高]",
            "air_medium": "潮湿空气感，烟雾/水汽≤1层，光晕渗化（halation）明显",
            "optics_lens": "镜头区间：[35mm, 85mm]，大光圈浅景深，前景门框/玻璃遮挡，轻微失焦",
            "material_response": "湿滑反光地面、玻璃反光、衣物柔软起皱、皮肤带潮润光泽",
            "motion_rhythm": "12fps拍摄放回24fps顿挫残影，1/8秒慢门拖尾，手持贴身微晃(<10cm)",
            "vfx_language": "无夸张法术粒子，仅允许光晕与霓虹闪烁",
            "ref_declaration": "只参考人物气质与配色倾向，不参考原片具体场景构图",
            "targeted_bans": "禁干净锐利数字影像、禁均匀布光、禁高帧率丝滑运动、禁塑料质感",
        },
        "ranges": {"contrast_min": 4, "contrast_max": 7, "lens_min_mm": 35, "lens_max_mm": 85},
        "writing_constraints": [
            "抽帧写成：'以12fps拍摄后放回24fps播放，形成顿挫残影'",
            "手持写成：'机位贴身跟随，幅度小于10cm的持续微晃'",
        ],
    },
    "lu_yang": {
        "id": "lu_yang",
        "name": "路阳（冷峻绣春 · 宿命快刃）",
        "genres": ["action", "historical", "wuxia", "drama"],
        "ai_readiness": "B",
        "summary": "冷青灰暗调与烛火暖橙对冲 + 窄巷纵深压迫 + 低机位贴身疾行跟拍 + 写实快刃",
        "slots": {
            "imaging_base": "写实电影数字底片，细腻胶片微颗粒，暗部层次扎实，高光克制",
            "anatomy_proportions": "真实成人头身比，面部保留风霜纹理、汗渍与疤痕，衣甲厚重磨损",
            "lighting_contrast": "光比区间：[1:5, 1:8]，冷青环境光与局部暖橙火光强对冲",
            "color_proposition": "主调冷青灰与铁锈暗棕，烛火/飞火星作高饱和暖点缀；饱和度区间：[低, 中]",
            "air_medium": "细雨、寒雾、扬尘与刀风卷起落叶（≤2层），冷空气通透感",
            "optics_lens": "镜头区间：[28mm, 50mm]，低机位贴身跟拍，狭窄走廊/竹林压缩纵深",
            "material_response": "锻打钢刃拉丝反光、湿冷石板、粗麻暗纹飞鱼服、雨水顺甲片滴落",
            "motion_rhythm": "蓄势极短、出刃爆发极快，三五合见生死，硬切落地不拖泥带水",
            "vfx_language": "物理系冷兵器火花、木屑飞溅与雨水斩裂，禁浮夸光污染",
            "ref_declaration": "锁定人物骨相、刀械制式与冷青暖火光比，不复用原镜头站位",
            "targeted_bans": "禁仙侠霓虹光效、禁洁净无尘古装棚拍、禁柔焦滤镜、禁原地花架子",
        },
        "ranges": {"contrast_min": 5, "contrast_max": 8, "lens_min_mm": 28, "lens_max_mm": 50},
        "writing_constraints": [
            "近身格斗强调兵器重量与受力反震，一镜只做1个主攻防任务",
            "保留环境冷暖双光源方向，避免整片灰黑糊成一团",
        ],
    },
    "short_drama_sharp": {
        "id": "short_drama_sharp",
        "name": "精品竖屏短剧（强冲突写实 · 默认推荐）",
        "genres": ["drama", "urban", "revenge", "romance"],
        "ai_readiness": "A",
        "summary": "清晰人物眼神光 + 强前景层次 + 3秒抓人构图 + 高可读肤质与克制冷暖反差",
        "slots": {
            "imaging_base": "现代电影级数字摄影，清晰锐利眼神光，自然皮肤纹理，无过曝磨皮",
            "anatomy_proportions": "写实东方骨相比例，保留年龄感与个体面部记忆点，服装贴合身份与磨损",
            "lighting_contrast": "光比区间：[1:3, 1:6]，明确主光方向+侧逆轮廓光分离人物与背景",
            "color_proposition": "主调随场次冷暖分明（日常暖中性 / 冲突冷青压迫），饱和度区间：[中, 中]",
            "air_medium": "干净空间透视，室外微尘或雨丝点缀（≤1层），保证人物面部清晰可辨",
            "optics_lens": "镜头区间：[35mm, 85mm]，竖屏9:16注重上下纵深与肩上过肩压迫感",
            "material_response": "真实织物褶皱、玻璃/金属环境反射、皮肤微光与泪痕/汗珠可见",
            "motion_rhythm": "2.5~4.5秒紧凑节奏，强反应切点，固定镜头占比≤10%",
            "vfx_language": "克制写实，系统面板/手机弹窗交后期图层叠合，画面本体不画乱码文字",
            "ref_declaration": "严格锁定主脸五官骨相与当场服装，单镜单主任务",
            "targeted_bans": "禁磨皮网红脸、禁画面内乱码字幕水印、禁平光棚拍呆站、禁多余手指",
        },
        "ranges": {"contrast_min": 3, "contrast_max": 6, "lens_min_mm": 35, "lens_max_mm": 85},
        "writing_constraints": [
            "所有镜头明确主光方向与背景环境，双人镜必写前景/中景/后景虚焦层次",
            "人物情绪用具体面部肌肉动作（FACS AU形态）表达，禁用抽象形容词",
        ],
    },
    "guoman_3d_epic": {
        "id": "guoman_3d_epic",
        "name": "高燃国漫3D写实（玄幻/末世/系统流）",
        "genres": ["xuanhuan", "action", "scifi"],
        "ai_readiness": "A",
        "summary": "高精PBR写实3D渲染 + 强阵营色对冲 + 体积光尘 + 动态镜头张力",
        "slots": {
            "imaging_base": "高精度次世代3D电影渲染，PBR物理光照与微表面粗糙度，锐利景深过渡",
            "anatomy_proportions": "7.5头身修长比例，清晰骨相差异与专属特征记忆点，发丝分缕动态解算",
            "lighting_contrast": "光比区间：[1:5, 1:9]，强轮廓逆光配合阵营能量主色点亮面部",
            "color_proposition": "高辨识度冷暖阵营撞色（如苍青/鎏金 vs 暗红/幽紫），饱和度区间：[中, 高]",
            "air_medium": "悬浮灵气微粒/碎屑/薄雾（≤2层），丁达尔光束层次分明",
            "optics_lens": "镜头区间：[24mm, 70mm]，低仰广角展气势，长焦特写抓微表情与兵器锋芒",
            "material_response": "次表面散射皮肤、丝绸暗纹金线、玄铁战损划痕与能量流光折射",
            "motion_rhythm": "快起手、强命中顿帧、清晰受力飞退轨迹，单镜动作单元不超负载上限",
            "vfx_language": "具象能量轨迹（剑气弧光/阵纹/碎石气浪），遵循一级/二级/三级冲击反馈分级",
            "ref_declaration": "锁定角色脸模与战损/换装变体资产卡，统一渲染管线质感",
            "targeted_bans": "禁廉价手游光污染、禁五官同质网红脸、禁动作拖慢对峙、禁画面内文字水印",
        },
        "ranges": {"contrast_min": 5, "contrast_max": 9, "lens_min_mm": 24, "lens_max_mm": 70},
        "writing_constraints": [
            "战斗冲击表现写成自然物理现象（震屏、碎光沿冲击环炸开），不写'三级冲击帧'等工程标签",
            "3秒镜头独立动作单元≤2个，4-5秒≤3个，避免多招式堆砌导致后半段动作坍塌",
        ],
    },
}


def get_director_style(style_id: Optional[str] = None, genre: str = "drama") -> Dict[str, Any]:
    """Return a director style parameter preset by explicit id or genre default."""
    if style_id:
        key = str(style_id).strip().lower()
        if key in DIRECTOR_STYLE_LIBRARY:
            return DIRECTOR_STYLE_LIBRARY[key]
        for preset in DIRECTOR_STYLE_LIBRARY.values():
            if key in preset["name"].lower():
                return preset
    g = str(genre or "drama").strip().lower()
    if g == "xuanhuan":
        return DIRECTOR_STYLE_LIBRARY["guoman_3d_epic"]
    if g == "action":
        return DIRECTOR_STYLE_LIBRARY["lu_yang"]
    return DIRECTOR_STYLE_LIBRARY["short_drama_sharp"]


def list_director_styles() -> List[Dict[str, Any]]:
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "genres": p["genres"],
            "ai_readiness": p["ai_readiness"],
            "summary": p["summary"],
        }
        for p in DIRECTOR_STYLE_LIBRARY.values()
    ]


# ---------------------------------------------------------------------------
# 2. E01-E15 Context Mapping (80/15/5 Weighting) + Forbidden Zone Whitelist
# ---------------------------------------------------------------------------

CONTEXT_MAPPING_TABLE: Dict[str, Dict[str, Any]] = {
    "E01": {"name": "主角觉醒", "core_80": "中景 + 低角度仰拍 + 缓推", "unlocks": [], "scene_hint": "废柴逆袭、顿悟开窍、第一次展现实力"},
    "E02": {"name": "反派登场", "core_80": "全景 + 低角度 + 逆光剪影 + 静态", "unlocks": ["A1"], "scene_hint": "大反派首次亮相、权力者入场"},
    "E03": {"name": "紧张追逐", "core_80": "手持呼吸感 + 长焦 + 快切", "unlocks": [], "scene_hint": "逃跑、追捕、时限紧迫"},
    "E04": {"name": "审讯对峙", "core_80": "正面居中 + 长焦 + 静态", "unlocks": ["A1"], "scene_hint": "审问、法庭、谈判僵持"},
    "E05": {"name": "孤独沉思", "core_80": "长焦 + 大光圈 + 空旷留白", "unlocks": [], "scene_hint": "独处、回忆、深夜自省"},
    "E06": {"name": "暴怒爆发", "core_80": "全景 + 大光圈 + 手持快摇", "unlocks": [], "scene_hint": "摔东西、情绪失控、冲突爆发"},
    "E07": {"name": "暧昧试探", "core_80": "长焦 + 大光圈 + 过肩静态", "unlocks": [], "scene_hint": "暗生情愫、欲言又止、肢体试探"},
    "E08": {"name": "内向退缩", "core_80": "过肩 + 长焦 + 手持微动", "unlocks": [], "scene_hint": "自卑、回避、被压制后退缩"},
    "E09": {"name": "突破内心", "core_80": "长焦 + 仰拍 + 缓推", "unlocks": [], "scene_hint": "鼓起勇气、下定决心、冲破心防"},
    "E10": {"name": "仪式威严", "core_80": "对称居中 + 长焦 + 静态", "unlocks": ["A1", "A7"], "scene_hint": "婚礼、审判、集体宣誓、登基"},
    "E11": {"name": "干脆决断", "core_80": "微距标点 + 静切动", "unlocks": [], "scene_hint": "关键道具特写+动作切换（掐烟、拍桌、落笔）"},
    "E12": {"name": "释放释怀", "core_80": "中景 + 俯拍 + 拉远 + 大景深", "unlocks": [], "scene_hint": "放下执念、和解、结尾舒缓"},
    "E13": {"name": "异化失控", "core_80": "强对称居中 + 全景 + 缓推", "unlocks": ["A1", "A3"], "scene_hint": "精神失序、制度压迫（慎用）"},
    "E14": {"name": "被困压抑", "core_80": "头顶贴边 + 全景 + 静态", "unlocks": ["A2"], "scene_hint": "牢笼感、阶级压迫、被监视"},
    "E15": {"name": "神性显现", "core_80": "背景过亮 + 逆光剪影 + 缓升", "unlocks": ["A6"], "scene_hint": "神迹、顿悟、超验瞬间"},
}

FORBIDDEN_ZONE_WHITELIST: Dict[str, str] = {
    "A1": "正面居中构图（仅 E02 反派权力凝固 / E04 审讯压迫 / E10 仪式感 / E13 异化对称可解锁）",
    "A2": "头顶贴边压迫构图（仅 E14 牢笼压抑可解锁）",
    "A3": "强对称几何压迫（仅 E13 异化失控可解锁）",
    "A6": "大面积背景过曝逆光（仅 E15 神性显现/顿悟可解锁）",
    "A7": "仪式性绝对对称（仅 E10 仪式威严可解锁）",
}


def validate_context_decisions(decision: Dict[str, Any]) -> Dict[str, Any]:
    """Verify E01-E15 context IDs and forbidden-zone whitelist compliance."""
    warnings: List[Dict[str, Any]] = []
    beats = decision.get("beats") or decision.get("emotion_anchors") or []
    valid_ids = set(CONTEXT_MAPPING_TABLE.keys())
    for idx, beat in enumerate(beats, 1):
        if not isinstance(beat, dict):
            continue
        cid = str(beat.get("context_id") or beat.get("id") or "").strip().upper()
        if cid and not cid.startswith("EX") and cid not in valid_ids:
            warnings.append({
                "code": "CTX_UNKNOWN_ID",
                "beat": idx,
                "message": f"节拍 #{idx} 使用了未定义的情境 ID '{cid}'（合法范围 E01-E15 或自定义 EX*）",
            })
        unlock = beat.get("unlocked_zone")
        if unlock and cid in CONTEXT_MAPPING_TABLE:
            allowed = CONTEXT_MAPPING_TABLE[cid]["unlocks"]
            zone_code = str(unlock).strip().split()[0].upper()
            if zone_code not in allowed:
                warnings.append({
                    "code": "CTX_ILLEGAL_UNLOCK",
                    "beat": idx,
                    "message": f"节拍 #{idx} 情境 {cid} 未授权解锁雷区 '{zone_code}'（允许 {allowed or '无'}）",
                })
    return {"status": "WARN" if warnings else "PASS", "beat_count": len(beats), "warnings": warnings}


# ---------------------------------------------------------------------------
# 3. FACS Micro-Expression AU Dictionary & Emotion Recipes
# ---------------------------------------------------------------------------

FACS_AU_DICTIONARY: Dict[str, Dict[str, str]] = {
    "AU1": {"name": "内眉上扬", "visual": "两侧眉头向上抬、额头中部起细横纹"},
    "AU2": {"name": "外眉上挑", "visual": "眉尾上挑（单侧即玩味挑眉）"},
    "AU4": {"name": "皱眉下压", "visual": "眉头聚拢下压、眉心竖纹加深"},
    "AU5": {"name": "上睑提升", "visual": "上眼睑抬高、虹膜上方露白增加"},
    "AU6": {"name": "颊肌抬升", "visual": "眼尾外眯起细鱼尾纹、眼下卧蚕隆起（真笑/忍哭）"},
    "AU7": {"name": "睑缘收紧", "visual": "上下眼睑绷紧、眼裂变窄、目光锐利审视"},
    "AU9": {"name": "皱鼻", "visual": "鼻根起横纹、鼻翼上提"},
    "AU10": {"name": "上唇上提", "visual": "上唇微掀、鼻唇沟加深（轻蔑/嫌弃）"},
    "AU12": {"name": "嘴角斜上拉", "visual": "嘴角向斜上牵动（配AU6为真笑，单给为假笑）"},
    "AU14": {"name": "单侧嘴角绷紧", "visual": "单侧嘴角向后绷紧现小凹（讥笑/口是心非）"},
    "AU15": {"name": "嘴角下拉", "visual": "嘴角向下压成下弧（委屈/悲伤）"},
    "AU17": {"name": "下巴上顶", "visual": "下唇被下巴顶起、颏部皮肤微皱（强忍/不服）"},
    "AU20": {"name": "唇角横拉", "visual": "嘴角水平向两侧紧拉变扁（紧张/恐惧/忍痛）"},
    "AU23": {"name": "双唇内卷变薄", "visual": "双唇向内收紧变薄（高度克制/发狠前）"},
    "AU24": {"name": "双唇抿压成线", "visual": "上下唇压紧成一条直线（隐瞒/隐忍/决绝）"},
    "AU25": {"name": "双唇微分", "visual": "上下唇自然分开一小缝、齿微露（愣住/屏息）"},
    "AU26": {"name": "下颌松开", "visual": "下巴放松微落、嘴微张（错愕/呆住）"},
    "AU43": {"name": "缓缓闭眼", "visual": "双睑自然下垂闭合（疲惫/承受）"},
    "AU45": {"name": "自然眨眼", "visual": "快速闭眼再睁（掩饰或停顿）"},
}

FACS_EMOTION_RECIPES: Dict[str, Dict[str, Any]] = {
    "克制愤怒": {"aus": ["AU4", "AU7", "AU23", "AU24"], "visual": "眉头聚拢下压、上下眼睑绷紧变窄、双唇抿压变薄成直线、下颌咬肌微鼓"},
    "轻蔑冷笑": {"aus": ["AU10", "AU14", "AU2"], "visual": "单侧眉尾微挑、上唇极轻掀动、单侧嘴角向侧后绷紧成讥笑"},
    "委屈强忍": {"aus": ["AU1", "AU4", "AU15", "AU17"], "visual": "内眉头微挑成八字、眼眶泛红、嘴角下垂同时下巴微顶强忍不哭、喉结轻动"},
    "震惊错愕": {"aus": ["AU1", "AU2", "AU5", "AU26"], "visual": "整条眉毛瞬间抬高、上眼睑上提虹膜上方露白、下颌微松双唇微张、呼吸一滞"},
    "假笑敷衍": {"aus": ["AU12"], "visual": "仅嘴角向斜上拉起，眼尾与眼下毫无笑意收紧，眼神保持冷静审视"},
    "真切喜悦": {"aus": ["AU6", "AU12"], "visual": "嘴角自然上扬同时眼尾眯起细纹、脸颊苹果肌向上抬升"},
    "心虚闪躲": {"aus": ["AU45", "AU20", "AU28"], "visual": "眨眼频率突然加快、视线先向下瞟再迅速移开、双唇轻吸内收、耳尖微红"},
    "绝望崩溃": {"aus": ["AU1", "AU4", "AU15", "AU43"], "visual": "内眉上挑眉心拧紧、嘴角无力下拉、眼睑缓缓垂落、肩头随呼气垮下"},
}

VAGUE_EMOTION_REWRITES: Dict[str, str] = {
    "表情复杂": "内眉微拧(AU1+AU4)、嘴角抿紧成线(AU24)、眼神先错开半秒再定回对方",
    "神色复杂": "眉心微聚(AU4)、双唇轻吸内收(AU28)、喉结一次轻微吞咽",
    "满脸愤怒": "眉头下压聚拢(AU4)、上下眼睑绷紧变窄(AU7)、双唇收紧变薄(AU23)、下颌咬紧",
    "非常愤怒": "眉头下压聚拢(AU4)、眼裂收窄目光逼视(AU7)、咬肌鼓起、鼻翼轻张",
    "十分悲伤": "内眉头斜上抬起(AU1+AU4)、嘴角下垂(AU15)、下巴微顶强忍颤抖(AU17)",
    "非常开心": "眼尾眯起细纹脸颊上提(AU6)、嘴角自然斜上扬起(AU12)",
    "一脸震惊": "整条眉瞬间抬高(AU1+AU2)、上眼睑抬起露白(AU5)、下颌放松微张(AU26)",
    "露出轻蔑的表情": "单侧眉尾微挑(AU2)、上唇微掀(AU10)、单侧嘴角向后绷紧(AU14)",
    "眼神犀利": "上下眼睑微收紧(AU7)、目光锁定不眨、眉压眼微倾下巴",
    "内心挣扎": "眉头轻聚(AU4)、唇角横拉又抿压(AU20+AU24)、视线短暂下移后重新抬眼",
}


def suggest_facs_rewrites(text: str) -> List[Dict[str, str]]:
    """Detect vague abstract emotion words and suggest concrete FACS AU visual prose."""
    src = str(text or "")
    hits: List[Dict[str, str]] = []
    for vague, concrete in VAGUE_EMOTION_REWRITES.items():
        if vague in src:
            hits.append({"vague": vague, "facs_visual": concrete})
    return hits


# ---------------------------------------------------------------------------
# 4. Character Visual Diversity Anti-Cloning Matrix (Stage 8 guard)
# ---------------------------------------------------------------------------

MEAN_CLICHE_TERMS: Tuple[str, ...] = (
    "瓜子脸", "鹅蛋脸", "五官精致", "棱角分明", "英俊帅气", "美丽动人", "气场强大",
    "剑眉星目", "大眼睛", "高鼻梁", "樱桃小嘴", "深邃眼眸",
    "皮肤白皙", "光滑细腻", "年轻帅气", "黑色短发", "黑色长发", "长发飘飘",
    "黑色西装", "白色连衣裙", "古装长袍",
)

FACE_SHAPE_BUCKETS = {
    "square_jaw": ("方颌", "宽下颌", "方脸", "硬朗", "国字", "square jaw"),
    "narrow_lean": ("窄长", "清瘦", "凹颊", "尖下巴", "窄脸", "lean", "narrow face"),
    "high_cheek": ("菱形", "高颧", "颧弓", "太阳穴略凹", "high cheekbone"),
    "round_soft": ("圆润", "短圆", "苹果肌", "钝感", "圆脸", "round face"),
    "broad_full": ("脸宽", "颊厚", "饱满", "双下巴", "broad face"),
}

COLOR_BUCKETS = {
    "black_dark": ("黑", "玄色", "炭灰", "深灰", "乌黑", "black", "charcoal"),
    "white_ivory": ("白", "米白", "月白", "象牙", "white", "ivory"),
    "blue_navy": ("蓝", "藏青", "靛青", "雾蓝", "青灰", "navy", "blue", "slate"),
    "red_crimson": ("红", "绯红", "酒红", "暗红", "朱红", "crimson", "red", "burgundy"),
    "green_olive": ("绿", "墨绿", "军绿", "豆绿", "松青", "olive", "green", "emerald"),
    "brown_earth": ("棕", "驼色", "卡其", "褐", "赭", "咖啡", "brown", "khaki", "camel"),
    "gold_yellow": ("金", "明黄", "姜黄", "杏黄", "gold", "amber", "yellow"),
    "purple_violet": ("紫", "绛紫", "藕荷", "violet", "purple"),
}

DISTINCTIVE_ANCHOR_HINTS = (
    "泪痣", "眉尾痣", "唇角痣", "痣", "酒窝", "梨涡", "虎牙", "高低眉",
    "疤", "创可贴", "白发", "眼镜", "耳钉", "耳骨钉", "耳环", "雀斑",
    "胡茬", "络腮胡", "山羊胡", "法令纹", "眼袋", "泪沟", "川字纹", "单眼皮", "丹凤眼", "驼峰鼻",
    "scar", "mole", "freckles", "glasses", "stubble", "beard", "dimple",
)


def _match_bucket(text: str, buckets: Dict[str, Tuple[str, ...]]) -> str:
    low = text.lower()
    for name, keywords in buckets.items():
        if any(k in low for k in keywords):
            return name
    return "unspecified"


def audit_character_diversity(
    characters: Sequence[Dict[str, Any]],
    prompts: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build the full-cast Character Visual Diversity Matrix and flag AI-cloning risks.

    Checks:
    1. Mean-regression cliché blacklist ("瓜子脸/剑眉星目/黑色西装" without concrete structure).
    2. Unique facial memory anchor presence per main character.
    3. Cross-character collisions in face-shape bucket & dominant costume color bucket.
    """
    prompt_by_asset: Dict[str, str] = {}
    for p in prompts or []:
        if isinstance(p, dict) and p.get("asset_id"):
            aid = str(p["asset_id"])
            prompt_by_asset[aid] = (prompt_by_asset.get(aid, "") + " " + str(p.get("prompt") or "")).strip()

    matrix: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    shape_counter: Dict[str, List[str]] = {}
    color_counter: Dict[str, List[str]] = {}

    for idx, ch in enumerate(characters or [], 1):
        if not isinstance(ch, dict):
            continue
        cid = str(ch.get("asset_id") or ch.get("id") or f"CHR-{idx:03d}")
        name = str(ch.get("name") or cid)
        combined = " ".join(
            str(ch.get(k) or "")
            for k in ("identity", "description", "appearance", "visual", "base_styling", "costume", "hairstyle")
        ) + " " + prompt_by_asset.get(cid, "")
        cliches = [c for c in MEAN_CLICHE_TERMS if c in combined]
        has_anchor = any(h in combined.lower() for h in DISTINCTIVE_ANCHOR_HINTS)
        shape_bucket = _match_bucket(combined, FACE_SHAPE_BUCKETS)
        color_bucket = _match_bucket(combined, COLOR_BUCKETS)

        row = {
            "asset_id": cid,
            "name": name,
            "face_shape_bucket": shape_bucket,
            "costume_color_bucket": color_bucket,
            "has_unique_anchor": has_anchor,
            "cliche_hits": cliches,
        }
        matrix.append(row)

        if shape_bucket != "unspecified":
            shape_counter.setdefault(shape_bucket, []).append(name)
        if color_bucket != "unspecified":
            color_counter.setdefault(color_bucket, []).append(name)

        if cliches:
            warnings.append({
                "code": "DIV_CLICHE_MEAN_FACE",
                "asset_id": cid,
                "name": name,
                "hits": cliches,
                "message": f"角色 '{name}' 含均值网红脸套话 {cliches}，建议替换为具体骨相/眉眼/面料磨损描述",
            })
        if not has_anchor:
            warnings.append({
                "code": "DIV_NO_MEMORY_ANCHOR",
                "asset_id": cid,
                "name": name,
                "message": f"角色 '{name}' 缺少唯一面部记忆点（如泪痣/疤痕/眼镜/胡茬/法令纹/雀斑/虎牙等），易与配角撞脸",
            })

    # Cross-character collision check (when >=2 characters share same bucket heavily)
    if len(matrix) >= 2:
        for bucket, names in shape_counter.items():
            if len(names) >= 3 or (len(matrix) <= 3 and len(names) == len(matrix)):
                warnings.append({
                    "code": "DIV_FACE_SHAPE_COLLISION",
                    "bucket": bucket,
                    "characters": names,
                    "message": f"多名角色骨相脸型落入同一档 '{bucket}'（{', '.join(names)}），建议拉宽骨相差",
                })
        for bucket, names in color_counter.items():
            if len(names) >= 3 or (len(matrix) <= 3 and len(names) == len(matrix)):
                warnings.append({
                    "code": "DIV_COSTUME_COLOR_COLLISION",
                    "bucket": bucket,
                    "characters": names,
                    "message": f"多名角色主色相撞车 '{bucket}'（{', '.join(names)}），建议拉开主/辅/点缀色相",
                })

    return {
        "status": "WARN" if warnings else "PASS",
        "character_count": len(matrix),
        "matrix": matrix,
        "warning_count": len(warnings),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 5. Scene 5-Panel Grid Prompt Template (Left 2/3 High-Angle + Right 1/3 4-Way)
# ---------------------------------------------------------------------------

def build_scene_five_grid_prompt(
    scene: Dict[str, Any],
    style_prefix: str = "",
) -> Dict[str, Any]:
    """Build a 16:9 5-panel scene spatial truth-source prompt (1 slot = 5 views, no people).

    Layout (manju-laoli V8.2.0):
    - Left 2/3 width: High-angle spatial overview establishing furniture/anchor coordinates
    - Right 1/3 width: 4 stacked equal-height directional views (Front / Back / Left / Right)
    """
    sid = str(scene.get("asset_id") or scene.get("id") or scene.get("scene_id") or "SCN-001")
    name = str(scene.get("name") or scene.get("location") or sid)
    tod = str(scene.get("time_of_day") or scene.get("time") or "日间")
    desc = str(scene.get("description") or scene.get("visual") or name).strip()
    space_type = str(scene.get("space_type") or "室内").strip()
    anchors = scene.get("spatial_anchors") or []
    anchor_str = "；".join(str(a) for a in anchors) if isinstance(anchors, list) and anchors else f"固定陈设与空间边界保持四向严格一致"
    light = str(scene.get("lighting") or f"{tod}自然有源主光，方向跨五格严格统一，光比层次清晰")

    parts = []
    if style_prefix.strip():
        parts.append(style_prefix.strip())
    parts.extend([
        f"16:9 横版五宫格纯场景空间参考板（全图严格共5格、无黑边无留白）：",
        f"左侧占2/3宽度为【格1·高角空间鸟瞰全景】，完整呈现「{name}」（{space_type}，{tod}）三维尺度与固定陈设拓扑位置；",
        f"右侧占1/3宽度纵向等高排列4个视角小格：【格2·正面立面】【格3·背面立面】【格4·左侧立面】【格5·右侧立面】，四向细节与左图鸟瞰严格交叉对应不左右颠倒。",
        f"场景描写：{desc}。",
        f"固定空间锚点：{anchor_str}。",
        f"光照基准：{light}。",
        "纯空镜无任何人物、人影、动物、文字、标注框或水印。",
    ])

    return {
        "asset_id": sid,
        "image_id": f"{sid}__five_grid",
        "kind": "scene",
        "reference_role": "scene_five_grid",
        "aspect_ratio": "16:9",
        "prompt": "".join(parts),
        "negative": "人物, 人影, 剪影人, 动物, 文字, 水印, 编号标签, 第6格, 黑边, 视角矛盾",
        "reference_requirements": "左2/3高角鸟瞰 + 右1/3纵向正/背/左/右四向共5格，无人纯空镜",
    }
