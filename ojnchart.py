"""O2Jam .ojn chart + .ojm sample bank parser (HX difficulty).

OJN: header (song id, 'ojn', genre, bpm, levels EX/NX/HX, note
counts, durations, package offsets, title/artist/charter/ojm name),
then note packages per difficulty: measure i32, channel i16,
event count i16; each event 4 bytes (value i16, vol/pan u8,
type u8). Channels: 0 tempo (float bits), 1 measure fraction,
2-8 lanes, 9+ background samples. Note type 2 = hold start,
3 = hold end, else tap. Value = sample id in the .ojm.

OJM M30: 28-byte header, then per sample a 52-byte header
(name, chunk size u16 at +32, ...) followed by the sample data,
XOR-obfuscated with the repeating key 'nami' (Ogg Vorbis for
most samples). Old OJM/OMC: WAV samples (id 0..999) then OGG
samples (id 1000+); OMC WAV data is rearranged/inverted.
"""
import io
import os
import struct
import wave

from voschart import Chart, Note, TempoMap, TT_PER_QUARTER




def _is_hanja(c):
    # incl. compatibility ideographs (契 in 삯쟉쏵契혓 = 婚礼进行曲)
    return ("\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf"
            or "\uf900" <= c <= "\ufaff")


def _lvl1_ratio(hanzi):
    """Share of hanzi in GB2312 level 1 (the common 3755)."""
    if not hanzi:
        return 1.0
    n = 0
    for c in hanzi:
        try:
            b = c.encode("gb2312")
        except UnicodeEncodeError:
            continue
        if len(b) == 2 and b[0] <= 0xD7:
            n += 1
    return n / len(hanzi)


# 2500 most common hanzi: a GBK reading made only of these
# is a Chinese title (大地/店安/沙罗曼蛇)
_COMMON_HANZI = set('一是人了不在有大中国和为这上他个地年来我会以到时要出的生学说道民家子也成行下们于后就发自之对得主长可过天作分方用多你着部能市等业全里工公经本都而高政法面门动日进区事代那去心小同北定开产前其军还然起种所如现理机体表力好外与文当两实重新三么只山水关明从化平建又制南内西没此将员名手最东头者月间无安看见各城十相但已些正口通想度加第她合院物性战由位常点海意场武使次二向治因立数样身情入原问把路被并利石老教万知级量任江及应省资委务元美特期世湖回系比气汉总展电科金先声提品设或义王社很统处四首共马形己儿司太目基领队直计别女权话少流命至报米给打变果书清活几州华解议更称程今决张导术府才保交放管结师便走达族反再题色五京河接条规式县白它改风光运信受什组听布百济党指论强做取技黄神选记斯真却职号界件花类何眼兵传带空干农边据集联古广完质阳难增历史专官每住商即步认车台林必死游举线言皇土团收考求德叫近备研争非具李众连调感转笑革该持始英克士尔让拉思根格造较际亲单朝红型价校约器字段周亚深候则功属积快图火千准究往极育装许参半令吃观鱼精办像帝八复影告远群包整构料随划算象容示投势热值夫网望源息语股铁断派速怎需片爱律纪支早况病境证编越局推满且列觉服双未居除乐企引标确织初青志率项飞球节察龙响药站施均消客失轻存低甚般击曾防请离落显罗营足素视护副食创余照兴占巴虽洲村费易试星木黑左宝置跟央识维采六底宫房音环案批切斗富乡另倒若按查故突责严桥模仅胜杀围席态破承招杨负层须父供续状域似依银范修找九致密终血旅钱赛独细效玉冲获习医演毛尽脸弹楼艺航陆右协七攻镇检写苏宗章注阿抗弟坐验封紧劳户优财养适陈喜卫排射哥油刻留急降念云微伤例景拿绝阶座刘刚害印亿沙母酒助闻超审待压升送监策略限竟香配藏敌呢差仍兰温园树征善波哪词岛止预怕继皮执味份角草男普答益谁船惊核街夏宣掌田久著画辑奇尼剑吧谈背免孩礼材愿洋春架筑括晚乱乎讲尚良友临激刀夜室既敢邦挥昌板胡欧福港叶简苦担句岁荆贵娘守辖威宜衣帮块堂额错剧充欢够孙班呼阵销坚练脚退读测吴希宁换版异某顾曲楚典朱毒菜判救宋茶洪含顺啊鲜败货矿端兄归冷忙买险康评肉吗厂永哈沉散遗停笔假输牛洞松渐顶训录否述毕督控丰献姑忽爷互亮纳襄登咱钟伯臣雄季脑介鄂召饭暗扩祖齐短烈赶牌恩诉移诗础露届蒙静喝盘卖植授伊湾博痛减穿逐秘庭陵固禁票灵杂姓泽吸侧庆妈遇追甲馆补唐炮沿殿刺怪彩俄旧警索岸轮妇载靠附毫怀软骨探雷旁罪枪牙迎序慢盛雨墙恶谷顿危稳熟概酸操诸绿佛荣针托宽折野付午肯库厚缺罢耳屋嘴末谢巨培页瓦款犯困店智拥雪翻圣戏旗吉婚奖岩疑币圆歌廷健卡烧析讨跑烟误仙疗舞亡闭汽伸脱秋姐繁侵川莫麻秀借寻私岗卷跳丽横驻套兼您君丁束纸夺袁灯坏坦丝径购阴床瞧择墓宪峰遍鲁庙掉丹桃御舰避售怒课播拔奥延虚隐粮络遭摇潜庄混厅婆奴鼓赵访睡震予童徐韦殖抓拜吨扬址洛休纵逃染纷贸透汇灭蛋森仪塔距狐融郡缓聚盖拍迹忠释润粉涓孔岭搜紫虑促抵钢塞寺津液码虎坛珍硬梁奔累役偏迫锛凡损壁哭替税综伦冰盟挂韩竞乌尤弱铺妹秦尊竹珠迅脉泥鬼纯睛刑途隆潮幅杯握谋剂幸奉乘抱朋谓频崇壮骑紝恐享鸡虫绍铜呈泛械摆欲奶敬措爆暴签猛郭嘉障缩亦废搞胞埃曰撤暖寒订俗绩阻盐萨勒忘奏孝贴灰梅触玩默醒胸莲篇柱裁啦淡抢捕闹纺截讯朗誉雅忍梦伙勇峡徒丈尾迷唱泉泰佳残闪伍呀疾署剩贼冠倾豆申贫诺麦泪羊尖辈镜涉贡爹缘摩妻殊贝零映甘骂糖岳饮奋棉雕跃汗冒渡努赞启阁斤裂患伏池鹿洗劲晋倍圈媒箭沟锋胆凭挑抬闯隔弄曹汤苗迁叹唯振储贯彻桌祭符僧衡炸旋喊凤黎郎援肥磁忌赏辽祥董仁辛瑞询敏浪貌毁昨巧腿抽荷陷焦净腹弃乃湘亩滑狗冬宏皆番尸伟桂览恢龄绕趣晶坡魏摸伴墨浓绪舍蓝荡阅井鸿旦惯症鸟窗扎辞聘穷堰宇键荒递恨隶厉杜闲腰袭侍灾涨叔湿寨幕豪郑磨浮薄券赤腐译租氧戴邓煤肠牧孤诏妙旨堡册锅胖柳阔吹丘趋锦颜悬陶拳诚尺晓插蒋艇勤穴摄燕垂罚辆戒稀腾粗袋绘炎氏肩枝狂泊估杭扑臂哲寡偷懂琴悲盾炒稍矛愈籍颁吐呆违亭眉撞贷刊巡屈堆曼饰碎滚悉寄浜迟描污辅魔烦鼻盗餐幼凉仗冈澳驾銆菌肚肃爸仰抚慈扶盆仿炼纲倘碗杰忧惜扫暂祝跨渔宾漫寿猪涌凝邻赴恰劝仇践顷赋悄莱拟贤愤姆乏轰粒逼傅陕昆溶葬燃魂挺腊耐犹辉乳陪颇斜棋殑熊浅沈姊返翼丧拖惨俊驱袖惠涂添牵咸详碰割侯纤柔档糊岂跪拒覆绣吓宿偶揭赖烤卢娃颗邮扇伐循衰弦凯羽枚帅锁疏搭俱帐胶赫鐨埋蒸壳剉彼脏箱浙弯瓜挡拱筹疆肿膜刷杆凶债甜泡玄贾谱夹乾遣薪灌咬尘填廊钻丛狼牢脊熙卒碑漠躲削徽踏贺朵遵狠菲撒扰蛇锡炉纹匹亏鉴慕跌慌穆邀芳爬豫吾奸棒淮捷耕艘齿醉脂兽滴盈卵滋柴溪妃浠碍瓶辩遂怨拨肌俘挖恒励鸣肝腔偿秒拦允塑拆靖耗凌披胁吏纽烂尝垸辟耶艰佩敦疼荐厘匠柏悠壤拾乔轴妖喷掩璃孟轨歇猜晨坊桑堤畅瞎氨辨鞋昏恭畜浩迪雾丢咨擦窝洁飘捉搬奈肤愁砖辣幽嘛赢藕挤舒狮耀诊扣篮尿唤梯勾霍舌侠筋枢屏衙殷栏纠链恋惧笼寸冶弥晃叙吊哩稿娜剥拼欺榜囊汪逆骗堪猎棺胎俩郊掘匆缝乙藻携慧函辱扯嫩癌悟滩祸秉慰驰狱砍糕漏吞纬茅渠催踪叛浑牲杖鞭腺邪欣汝碳彭咐椒绳颈漆遥夷郁斑忆阀卑宴抑逻嫁扭胃仔恼贪兆庸屽僭疯侦鹰驶斩鹤猴蜂瘦赐闷柄椅轿拓扮砂傻粘辐啥鏄伪抛玻昂圳侨吟刃饱吕玛碱冯仓钦哼庞儒叉泄臭艾蓉鼠祯捧舱坝芙瘤勃敲帽吻契舟夸葡剪抖霸艳宸聪仆躺瑶谦炭卧袍猫珊溜漂衔苍坑串浆碧巷咽铸押惩迈锐颤疲滨履盒宅喀饿缠翁幻逢扁旱罕怜姻蓄磷惟槸帕掠稻劫撑姿肾胀慎哨摔谨鹅丑塘肺镑趁蜀兑哦贞禧葛仲惑蔡踢妥筒诞禀朴祀饼萄狭澶杩赔绵诱卜陀呵抹疫辰顽蓬摊倡浦账矩翠煌茂畏劣氛廉鸭瓷戈秩弗悔尉挣拐鼎芦睁脾聊株枯纱幺冻唇茫哀芬轩蛮醇棍晕嫂宙酷郧欠稷鹏孕槽栖吩姚昭罐叠墩盼舆芒酬斥捐斋簡眠脆萧璋皱卿蚀淋卓翰钉棣丫宰阐翅沃挨霖哄爵涔衫逊铭戚旺硕擅嫌赌隋肖饶沪雇罩煎丐掷誓摘竴冤坤屁竭屾宛菱厌矮潭渊俺崖氢棚喇涵裕溃堵媳抄鍙怔蒂肢瑜泌甫檐鏈寂颠撰逝霜羞铅佐帖硫蹈鍦瞬痕爽挽禅娶柯屯韵婴悦肴螺凑兹烛歼毅杉慨钧渗蜜遮窑谐厦柜匈喉愧栽扔苯谊肆霞吵屼笉夕壶赚尹窄弓谭盲勋饲窟俞嗣煮巾裤膨奠瞪珞愚膏喘姜膀蔬糟僚匾妄畴喂沔耻牺旭妨硅崩雌陛卸砸贩竖佸攀晒伞惹裹屠汁擒鳞佣渴浣叩龟雀掀唉泼亥僵屡瞒哊璇厮刮钩桐谅隙丞盯霉侄逸浸爪阙坟咳宠脖彪朕虹衍甸鳍讼虾芝涛巩熔峻怖嘿磕洒掏枣滞鈥舅昔哑焕娱芯衷捞卦旬矣茨蜡喻挪婶琉枕娇豹厨傲腕巢氯燥焚')

# 500 most common hangul syllables (derived from the
# FrequencyWords Korean list, CC BY-SA): a pure-hangul EUC-KR
# reading using only these is real Korean (서태지/바다/아이유),
# so the common-hanzi GBK rule below must not flip it; GBK
# mojibake hangul (댕뒈/엥크) always uses a rarer syllable
_COMMON_HANGUL = (
    "이그가어아요지다는고을내에거게하나해있리야안은니네한수도기말난서제자사를마들로우전만저일건의할것시신"
    "좀여라래오없무너알보왜면더데대걸당잘정죠좋돼때날모했같스못주않인상세생장으넌와구러었런금까두진미음부"
    "람겠려든줄간예았소뭐분슨럼문바위번렇되누죽실봐린각냥중히응비디적드군직물원또될치엄른조계집랑님방널살"
    "습싶터잖테냐발동워차속빠늘르명약단갈맞과버남얘애떻많선필녀화몇온괜찮새씨찾친년절입둘길됐된잠운왔경던"
    "트처작피심크놈긴짜올유얼개릴근관본타술식머결돈감레연몰참볼후돌큰손뭔영젠희달받닥배떤녕먹파언줘곳밤공"
    "행체빨막합준께불혼순함국져매깐성봤루쪽프통름믿질곧짓확끝형카법겁럴꼭호재양눈잡별반용키뇨열회엔완망론"
    "노항최총따존싫느임청힘목환침뒤떠역울편티코교점났먼움병갔죄학록란숨메력써포밖산겨쓰억악천딸쳐글첫벌설"
    "복험족뿐책혀굴종월앞맙박잔찰랬태딱베출였브옷갖멋닌싸몸토능끼쁜왕접담변꺼커강격송초째현듣석걱추놀혹꿈"
    "쉬퍼클료령렸평찍증앉낼갑밀업걔셨케벽켜셔락삶외칼표귀답팔팀뜻황범빌충칠똑떨쓸끔특놓텐멈즈잃척착릭쩌독"
    "웃잭판향졌헤허밥쎄짐백틀맥검냈엘급잊폭견씀빈랐렉셋춰깨캠슬등꾸줬샘탁멍획채투며블맘늦넘옥쟁쳤맡얻택십"
)


def _vote_enc(data):
    """Title+artist+charter jointly pick GBK/Big5 when one
    decodes both cleanly and EUC-KR fails or mixes hanja
    (快乐崇拜/潘玮柏vs张韶涵: title alone reads as Hangul)."""
    # charter (204) counts as evidence too: 卡农's charter is
    # Chinese even though its artist is ASCII
    raws = [data[o:o + s].split(b"\x00")[0]
            for o, s in ((108, 64), (172, 32), (204, 32))]
    # kana in an EUC-KR reading is a Japanese title
    # (春を待つ); do not let Big5 vote over it
    for raw in raws[:2]:
        try:
            kr = raw.decode("euc-kr")
        except UnicodeDecodeError:
            continue
        if any("\u3040" <= c <= "\u30ff" for c in kr):
            return None
    # EUC-KR readings all-hanja, no hangul/kana: a hanja title
    # (東方妖戀談/夢), not GBK/Big5 mojibake
    kr_all = ""
    for raw in raws[:2]:
        try:
            kr_all += raw.decode("euc-kr")
        except UnicodeDecodeError:
            kr_all = ""
            break
    if (any(_is_hanja(c) for c in kr_all)
            and not any("\uac00" <= c <= "\ud7a3"
                        or "\u3040" <= c <= "\u30ff"
                        for c in kr_all)):
        return None
    for enc in ("gbk", "big5"):
        ok = True
        hanzi = []
        kana = 0
        for raw in raws:
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                ok = False
                break
            hanzi += [c for c in text
                      if "\u4e00" <= c <= "\u9fff"]
            kana += sum(1 for c in text
                        if "\u3040" <= c <= "\u30ff")
            # kana is clean too (封印ミ鬼精靈/川田まみ are GBK);
            # without it Big5 wins and mojibakes them
            if any(ord(c) > 127 and not (
                    "\u4e00" <= c <= "\u9fff"
                    or "\u3040" <= c <= "\u30ff")
                    for c in text):
                ok = False
                break
        if not ok or not hanzi:
            continue
        # mostly level-2 hanzi = wrong encoding (Big5 張震嶽
        # read as GBK 眎綺喇); kana+half level-2 likewise
        # (莫札特 read as 馋ゾ疭)
        if enc == "gbk" and (_lvl1_ratio(hanzi) < 0.5
                             or (kana and _lvl1_ratio(hanzi) <= 0.5)):
            continue
        kr_bad = False
        for raw in raws:
            try:
                kr = raw.decode("euc-kr")
                if any(_is_hanja(c) for c in kr):
                    kr_bad = True
            except UnicodeDecodeError:
                kr_bad = True
        if kr_bad:
            return enc
    return None


def _str(data, off, size, force_enc=None):
    raw = data[off:off + size].split(b"\x00")[0]
    if force_enc:
        try:
            return raw.decode(force_enc)
        except UnicodeDecodeError:
            pass
    # Chinese-server titles are GBK but also decode as EUC-KR
    # mojibake (七里香 -> 펌쟁窮): if GBK gives all common
    # hanzi, prefer it; Korean titles fail that test or keep
    # Hangul in the EUC-KR reading with a higher score
    try:
        gbk = raw.decode("gbk")
        hanzi = [c for c in gbk if "\u4e00" <= c <= "\u9fff"]
        try:
            kr = raw.decode("euc-kr")
        except UnicodeDecodeError:
            kr = ""
        kr_hanja = [c for c in kr if _is_hanja(c)]
        if hanzi and kr_hanja and len(hanzi) >= len(
                [c for c in gbk if ord(c) > 127]) * 0.8:
            try:
                "".join(hanzi).encode("gb2312")
                if _lvl1_ratio(hanzi) >= 0.5:
                    return gbk
                # mostly level-2 hanzi against an all-hanja
                # EUC-KR reading: the hanja is the real title
                # (福爾摩斯, not 茇斐丐拶)
                if kr and not any("\uac00" <= c <= "\ud7a3"
                                  for c in kr):
                    return kr
                return gbk
            except UnicodeEncodeError:
                pass
        # GBK reading of only common hanzi against a pure-hangul
        # EUC-KR reading: Chinese bytes that happen to read as
        # hangul (大地/刘德华/高达). Korean titles read as GBK
        # into rarer hanzi, so they stay Korean. Repeated single
        # hanzi excluded (멍멍멍멍! is not 港港港港!)
        nonascii = [c for c in gbk if ord(c) > 127]
        if (len(hanzi) >= 2 and len(set(hanzi)) >= 2
                # · separator allowed (理查得·德莱克曼)
                and all(c in hanzi or c in "·・" for c in nonascii)
                and all(c in _COMMON_HANZI for c in hanzi)
                and kr and all(ord(c) < 128 or c in "·・"
                               or "\uac00" <= c <= "\ud7a3"
                               for c in kr)
                # ...unless the hangul reading is real Korean:
                # all-common syllables (서태지/바다/아이유) veto
                and any("\uac00" <= c <= "\ud7a3"
                        and c not in _COMMON_HANGUL for c in kr)):
            return gbk
    except UnicodeDecodeError:
        pass
    # EUC-KR reading mostly kana is Japanese (春を待つ/
    # クリスタライズ), not Big5 mojibake
    try:
        kr = raw.decode("euc-kr")
        kana = [c for c in kr if "\u3040" <= c <= "\u30ff"]
        nonascii = [c for c in kr if ord(c) > 127]
        if len(kana) >= 2 and len(kana) * 2 >= len(nonascii):
            return kr
    except UnicodeDecodeError:
        pass
    # Taiwan titles are Big5 (第II天堂): prefer when Big5
    # gives clean hanzi and GBK/EUC-KR readings look mixed
    try:
        big5 = raw.decode("big5")
        hanzi = [c for c in big5 if "\u4e00" <= c <= "\u9fff"]
        nonascii = [c for c in big5 if ord(c) > 127]
        gbk_clean = False
        try:
            g = raw.decode("gbk")
            gbk_clean = all(
                ord(c) < 128 or "\u4e00" <= c <= "\u9fff"
                for c in g) and any(
                "\u4e00" <= c <= "\u9fff" for c in g)
        except UnicodeDecodeError:
            pass
        if hanzi and len(hanzi) == len(nonascii) \
                and not gbk_clean:
            return big5
    except UnicodeDecodeError:
        pass
    from voschart import decode_text
    return decode_text(raw)


def _header(data):
    if len(data) < 300 or data[4:7] != b"ojn":
        raise ValueError("not an .ojn chart")
    bpm = struct.unpack_from("<f", data, 16)[0]
    levels = struct.unpack_from("<hhh", data, 20)
    offsets = struct.unpack_from("<iiii", data, 284)
    return {
        "song_id": struct.unpack_from("<i", data, 0)[0],
        "bpm": bpm, "levels": levels, "offsets": offsets,
        "title": _str(data, 108, 64, _vote_enc(data)),
        "artist": _str(data, 172, 32, _vote_enc(data)),
        "ojm": _str(data, 236, 32),
    }


DIFFS = ("EX", "NX", "HX")


def _split(path):
    for i, d in enumerate(DIFFS):
        if path.endswith("#" + d):
            return path[:-3], i
    return path, 2


def available_diffs(path):
    """Difficulty names actually present. Some charts ship only
    HX (EX/NX level 0, empty package range); listing those would
    create empty/garbage entries (2671 NX parsed the cover JPEG)."""
    path, _ = _split(path)
    with open(path, "rb") as f:
        data = f.read(300)
        size = os.fstat(f.fileno()).st_size
    h = _header(data)
    out = []
    for i, d in enumerate(DIFFS):
        end = h["offsets"][i + 1] or size
        if h["levels"][i] > 0 and end > h["offsets"][i]:
            out.append(d)
    return out or ["HX"]


def quick_metadata(path):
    path, di = _split(path)
    with open(path, "rb") as f:
        h = _header(f.read(300))
    return {"title": f"{h['title']} [{DIFFS[di]}]",
            "artist": h["artist"], "level": h["levels"][di],
            "source_type": 5, "difficulty": DIFFS[di]}


def load_chart(path):
    path, di = _split(path)
    with open(path, "rb") as f:
        data = f.read()
    h = _header(data)
    off = h["offsets"][di]
    # package region ends at the next difficulty / cover offset;
    # an empty range (missing difficulty) must stay empty, never
    # fall back to EOF (that parses the cover JPEG as notes)
    end = h["offsets"][di + 1] or len(data)
    end = min(max(end, off), len(data))
    bpm = h["bpm"] or 120.0
    raw = []          # (measure, frac, channel, value, volpan, type)
    tempo_events = []  # (beat_position, bpm)
    frac_events = {}   # measure -> beats per measure / 4
    p = off
    while p + 8 <= end:
        meas, ch, n = struct.unpack_from("<ihh", data, p)
        p += 8
        if n < 0 or p + n * 4 > end + 8:
            break
        for i in range(n):
            if ch in (0, 1):
                v = struct.unpack_from("<f", data, p + i * 4)[0]
                if v:
                    if ch == 1:
                        tempo_events.append(((meas + i / n) * 4, v))
                    else:
                        frac_events[meas] = v
                continue
            value, volpan, typ = struct.unpack_from("<hBB", data,
                                                    p + i * 4)
            if not value:
                continue
            raw.append((meas, i / n, ch, value, volpan, typ))
        p += n * 4
    # beat position -> seconds, integrating tempo changes;
    # fractional measures (channel 0) shorten a measure
    def beat_pos(meas, frac):
        pos = 0.0
        for m in range(meas):
            pos += 4 * frac_events.get(m, 1.0)
        return pos + frac * 4 * frac_events.get(meas, 1.0)
    tempo_events = [(beat_pos(int(b // 4), (b % 4) / 4), v)
                    for b, v in tempo_events]
    tempo_events.sort()
    def to_sec(beats):
        sec, prev_b, cur = 0.0, 0.0, bpm
        for b, v in tempo_events:
            if b >= beats:
                break
            sec += (b - prev_b) * 60.0 / cur
            prev_b, cur = b, v
        return sec + (beats - prev_b) * 60.0 / cur
    notes, bgm = [], []
    holds = {}
    for meas, frac, ch, value, volpan, typ in raw:
        if True:
            beats = beat_pos(meas, frac)
            t = to_sec(beats)
            tt = int(round(beats * TT_PER_QUARTER))
            vol = (volpan >> 4) & 0xF or 16
            pan = (volpan & 0xF) or 8
            sid = value - 1 + (1000 if typ % 8 > 3 else 0)
            typ %= 4
            if ch == 0:
                continue  # tempo change: rare, main bpm used
            if 2 <= ch <= 8:
                lane = ch - 2
                if typ == 3 and lane in holds:
                    note = holds.pop(lane)
                    note.dur = max(0.05, t - note.t)
                    note.dur_tt = max(1, tt - note.tt)
                    note.is_long = True
                    notes.append(note)
                else:
                    note = Note(tt=tt, dur_tt=96, pitch=60 + lane,
                                channel=0, program=0,
                                vol=40 + vol * 6, lane=lane,
                                is_user=True, t=t, dur=0.12)
                    note.sample_id = sid
                    note.pan = pan
                    if typ == 2:
                        holds[lane] = note
                    else:
                        notes.append(note)
            elif ch >= 9:
                bgm.append((t, sid, vol, pan))
    notes.extend(holds.values())
    notes.sort(key=lambda x: x.tt)
    duration = max([n.t + n.dur for n in notes] +
                   [t for t, *_ in bgm] + [0]) + 2.0
    chart = Chart(title=f"{h['title']} [{DIFFS[di]}]", artist=h["artist"],
                  level=h["levels"][di], source_type=5, notes=notes,
                  tempo_map=TempoMap.from_events(
                      [(0, int(60e6 / bpm))] +
                      [(int(b * TT_PER_QUARTER), int(60e6 / v))
                       for b, v in tempo_events]),
                  duration=duration,
                  file_name=os.path.basename(path))
    chart.bgm_events = bgm
    chart.ojm_path = os.path.join(os.path.dirname(
        os.path.abspath(path)), h["ojm"])
    chart.lanes = 7
    chart.bg_path = ""
    cover = data[h["offsets"][3]:] if h["offsets"][3] else b""
    chart.bg_bytes = cover if cover[:3] == b"\xff\xd8\xff" else b""
    return chart


def load_samples(ojm_path, progress=None):
    """{sample_id (1-based): (kind, bytes)} from an M30 .ojm."""
    with open(ojm_path, "rb") as f:
        data = f.read()
    if data[:3] in (b"OJM", b"OMC"):
        return _load_omc(data, decrypt=data[:3] == b"OMC")
    if data[:3] != b"M30":
        raise ValueError("unsupported .ojm format")
    count = struct.unpack_from("<i", data, 12)[0]
    p = struct.unpack_from("<i", data, 16)[0]
    key = b"nami"
    samples = {}
    for i in range(count):
        if progress is not None and i % 16 == 0:
            progress(i / max(1, count))
        if p + 52 > len(data):
            break
        size = struct.unpack_from("<i", data, p + 32)[0]
        codec = struct.unpack_from("<h", data, p + 36)[0]
        ref = struct.unpack_from("<h", data, p + 44)[0]
        raw = data[p + 52:p + 52 + size]
        # repeating-key XOR via big ints: the per-byte Python
        # loop took ~1.4s on V3 with no progress to show
        if raw:
            mask = (key * (len(raw) // 4 + 1))[:len(raw)]
            dec = (int.from_bytes(raw, "little")
                   ^ int.from_bytes(mask, "little")
                   ).to_bytes(len(raw), "little")
        else:
            dec = raw
        kind = "ogg" if dec[:4] == b"OggS" else "raw"
        sid = ref + (1000 if codec == 0 else 0)
        samples[sid] = (kind, dec if kind == "ogg" else raw)
        p += 52 + size
    return samples


_REARRANGE = [16, 14, 2, 9, 4, 0, 7, 1, 6, 8, 15, 10, 5, 12, 3, 13, 11, 7, 2, 10, 11, 3, 5, 13, 8, 4, 0, 12, 6, 15, 14, 16, 1, 9, 12, 13, 3, 0, 6, 9, 10, 1, 7, 8, 16, 2, 11, 14, 4, 15, 5, 8, 3, 4, 13, 6, 5, 11, 16, 2, 12, 7, 9, 10, 15, 14, 0, 1, 15, 2, 12, 13, 0, 4, 1, 5, 7, 3, 9, 16, 6, 11, 10, 8, 14, 0, 4, 11, 16, 15, 13, 12, 6, 5, 7, 1, 2, 3, 8, 9, 10, 14, 3, 16, 8, 7, 6, 9, 14, 13, 0, 10, 11, 4, 5, 12, 2, 1, 15, 4, 14, 16, 15, 5, 8, 7, 11, 0, 1, 6, 2, 12, 9, 3, 10, 13, 6, 13, 14, 7, 16, 10, 11, 0, 1, 12, 15, 2, 3, 8, 9, 4, 5, 10, 12, 0, 8, 9, 13, 3, 4, 5, 16, 14, 15, 1, 2, 11, 6, 7, 5, 6, 12, 4, 13, 15, 7, 14, 8, 1, 9, 2, 16, 10, 11, 0, 3, 11, 15, 4, 14, 3, 1, 0, 2, 13, 12, 6, 7, 5, 16, 9, 8, 10, 3, 2, 1, 0, 4, 12, 13, 11, 16, 5, 6, 15, 14, 7, 9, 10, 8, 9, 10, 0, 7, 8, 6, 16, 3, 4, 1, 2, 5, 11, 14, 15, 13, 12, 10, 6, 9, 12, 11, 16, 7, 8, 0, 15, 3, 1, 2, 5, 13, 14, 4, 13, 0, 1, 14, 2, 3, 8, 11, 7, 12, 9, 5, 10, 15, 4, 6, 16, 1, 14, 2, 3, 13, 11, 7, 0, 8, 12, 9, 6, 15, 16, 5, 10, 4, 0]


def _load_omc(data, decrypt):
    """Old OJM/OMC: WAV samples id 0..999, OGG id 1000+."""
    wav_start, ogg_start, filesize = struct.unpack_from(
        "<iii", data, 8)
    samples = {}
    p, sid = 20, 0
    acc_key, acc_cnt = 0xFF, 0
    while p < ogg_start and p + 56 <= len(data):
        fmt, ch, rate, brate, align, bits, _d, size = \
            struct.unpack_from("<hhiihhii", data, p + 32)
        p += 56
        if size:
            raw = bytearray(data[p:p + size])
            if decrypt:
                n = len(raw)
                key = ((n % 17) << 4) + (n % 17)
                block = n // 17
                plain = bytearray(raw)
                for b in range(17):
                    plain[block * _REARRANGE[key + b]:
                          block * _REARRANGE[key + b] + block] = \
                        raw[block * b:block * b + block]
                raw = plain
                for i in range(len(raw)):
                    temp = raw[i]
                    if (acc_key << acc_cnt) & 0x80:
                        raw[i] = ~raw[i] & 0xFF
                    acc_cnt += 1
                    if acc_cnt > 7:
                        acc_cnt, acc_key = 0, temp
            # wrap raw PCM as WAV for the decoder
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(max(1, ch))
                wf.setsampwidth(max(1, bits // 8))
                wf.setframerate(rate or 44100)
                wf.writeframes(bytes(raw))
            samples[sid] = ("wav", buf.getvalue())
        p += size
        sid += 1
    sid = 1000
    while p < filesize and p + 36 <= len(data):
        size = struct.unpack_from("<i", data, p + 32)[0]
        p += 36
        if size:
            samples[sid] = ("ogg", data[p:p + size])
        p += size
        sid += 1
    return samples
