"""The only frontend this host may load is a reviewed build from dcc-mcp/dcc-assistant."""

import hashlib
import os
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple, Optional


class Release(NamedTuple):
    version: str
    sha256: str

    @property
    def filename(self):
        return "dcc-assistant-web-{}.zip".format(self.version)


# Set in a reviewed host update after the shared frontend is released and tested
# disconnected. Never derive this value from a download, env var or CLI flag.
PIN: Optional[Release] = Release('0.1.10', 'c417708a7f2c1d30cb59cce274f2eb8d07c454e9d4ba8a3eb2eec379868fa241')


# The digest of the ZIP alone cannot authenticate unpacked, mutable files.
_ASSETS = {
    "LICENSE": "996ccdd37e61acff5617165b3b209bf9f6b5ff8736c9af6b9fe5d13ef4eb215e",
    "NOTICE": "e41ef65b6bb6b2e5cb608b0721adb7b993ebeefb9a7ed150428b459c5854102d",
    "TRADEMARKS.md": "65be4a05a4815a880316193a8215483fb26244d352e9345fa8b2a1e3c2db49bb",
    "assets/Markdown-DL2SjGrN.js": "9330ad7511387c5996a74ec3f5ac7a893d03e71382833654a0b3d4de7abbe07e",
    "assets/Preview-HLAXPz2b.js": "3ba239febbb7b639b3c9a078d3a3d12e8b3c40cbe69edb6ee9586eadd581f3da",
    "assets/buddy-32-Bs4p3UCo.png": "337331192221c2d32d0bed4236416c8e07adbb60a406a1c692b918b320a9130c",
    "assets/buddy-dark-D3I30kGe.svg": "b888e63113f5928950c9af7fb9669f5f962e670695108262b9313ddcf85674ca",
    "assets/buddy-light-CvIplAsp.svg": "ca627f2aff4939f91c19f7a89bbfb2bc571f2ec1cc14fb3da8dec5d47344c87e",
    "assets/chick-By-rpszp.webp": "abd73fee945f92e91c3ff424e0828f16207166905c579b8bc7d80ac2a7f92d0a",
    "assets/chick-blink-CKUEKm-h.webp": "c3d974a64698af4902d8c182f6cadfecb437606650313b4bfefa7c0ccaf6a8dd",
    "assets/chick-executing-CUwrvTuN.webp": "b6ddf76c94be3e17dc23839cb6fc51291421bd05d4cc9a762606b30e0264148a",
    "assets/chick-failed-mz4AWFHy.webp": "16e6bc7b7dfe24a7c2fe701cf7a1f13d9bb9229b553d2dc8d23510cd0d8ef6d0",
    "assets/chick-searching-Bs33g1aT.webp": "60c88ece14dad1792f0c357fee1d6ac3c20d26b73ec8a069119a83652984c712",
    "assets/chick-speaking-DnXMVVNE.webp": "03ab9267bce64424bdb7399d36fc34eead8fde5225d49aea3dcd66304aefb809",
    "assets/chick-success-CDIEetb-.webp": "13240bdcb7daeda48a71b0e7b5c4625ef0f8d052893119932209206a13aad4db",
    "assets/chick-thinking-6pMVXd0R.webp": "9c1d502a034dba583bcb950e03e6882b5ca33e6510fd07a68b5169ae70bcbae7",
    "assets/chick-waiting-CUGmnL6a.webp": "eb605fe0555099c6d292cc6ff4109dd8b73364d6b652ff7fb22f7cc0481e07b2",
    "assets/classic-CPpK-DLp.webp": "d4828a2fababf8edf752edbaf2dc835055ddea7c9de580e730b90c65a99189f8",
    "assets/classic-blink-BipuUXgh.webp": "2907c4fe09d59de14a505f4b12db8468bc68d997f1ba71f61ee9b2331a379cdf",
    "assets/classic-executing-NCXppHDn.webp": "f09c9d31309cff0d12149738977dd0e59be139ce3eb9c0159557493aa268943a",
    "assets/classic-failed-DPrPE257.webp": "76267fc495f3745b387603365fa5a1bcd2d640461eccc8b6c4878b2b8e824a0d",
    "assets/classic-searching-BcduDJeh.webp": "75d8c3cdaa3a3475bca19f5f8ba98a2af40688d087ca268e5fea149ff6a03a62",
    "assets/classic-speaking-BcvYQSy8.webp": "664080cfc23727de48ebd7e563ddf86284a0e6c3b2fd9f7945fc2a3f0427c35c",
    "assets/classic-success-ohgcKrnA.webp": "1b664823b76cf61295814dbeb8dbe86960174e3e3ee25d6a1e8809a286c1602b",
    "assets/classic-thinking-CaTnXwNd.webp": "3cb187878825548cadd8faea5a8279ea15ecfc4d7bae0cce58a6a7bb2448ac0e",
    "assets/classic-waiting-DCPOO86u.webp": "55577f3f9652a4cb50e60f485343a8d2b442f5de8266899bbad40207db6ad8bd",
    "assets/cua-CNMPypOH.png": "a600b05ff3c0c36abeded98d74db237d4af212f55cfb588aab4373c239948e24",
    "assets/cua-CmiMWy8k.png": "dedf89c2afacbb47cb891164d997eea8a9283263a47e3dceab05d1107abfefa4",
    "assets/cua-DF5VExHr.webp": "8832aa98348b6dbb7230dfaacca1b010d21df4c33ac4872a694cbca552e0d5ca",
    "assets/cua-DpRrNqc1.webp": "00892f6ba6a5a178b3e5f6b6c77c80e0f4de2256ebc725fd6a1e3b942d492277",
    "assets/cua-J3wxCmcB.png": "77e03806a245d000028a563f23a5f5e4cad84c37ecc61d5bb4a48d5677c3dc5a",
    "assets/cua-yCKImrFO.webp": "ebdf46a2bb438e384db146e00c7d0b92727ff18d41c2e2b4ed72ef89b467abd4",
    "assets/dcc-buddy-lockup-dark-DA5u8Xjc.svg": "86cc1d220c0f1f1cbc4b360b56e0cc9ac4d49da9e868864b4561493d3a6e43b1",
    "assets/dcc-buddy-lockup-light-L4NDIs52.svg": "c7109a79396b1a8d65cab7b51c8e19ad40cca4fdc1624cbfb9aa9f5b91f64cd5",
    "assets/dcc-buddy-lockup-mono-BSaBMDry.svg": "4f21bc25e980e4e58958bd958550940657c3314dbd565a2d4ed277e2b09ea56b",
    "assets/dcc-buddy-tile-wSrnnVl5.svg": "7dd13da100c32657403ef24b5e838b0b7454885139d5dd3b477de99eb3780e65",
    "assets/es-w7d10qx2.js": "24a7ac4e2d851aa6aa5e6bf3fc57e50711e4297eae67591f5ced6a1f1022ceb4",
    "assets/executing-B1gPZZiG.webp": "a37b4cb0a710b1f0038e3887d8f0171ad53269fcc2e2153a9294294b2fea3806",
    "assets/executing-BHe60Joi.webp": "7c368b9fc5567ced9021129a51be0de8563b760f279d989606f4c6d683a51c66",
    "assets/executing-C-ZIrbpD.webp": "b6809d55a7a18e5a4ce608f238e6bea6b5e6571a89199863efef997e5adad211",
    "assets/executing-DZ8IFgr4.png": "a0c9c97918e5abac5aed0908f70d14ed65fd01ee57bfbaf2b2bb5b4a6b2dedd5",
    "assets/executing-DjTHTWjY.png": "b04127b94f53d5d64b8a8574e8e6218c02907244c9d70323368403d722175422",
    "assets/executing-U3rsBZvx.png": "ced9adc8bf3e87b66082530029be9187a8c524a722fef3e8a72a6ec326385988",
    "assets/failed-Bn-1rNmk.png": "d35b620aba0e988b314ed523456f4ea67ea3a95471f660e45c5738b474d39e76",
    "assets/failed-BovqnH51.webp": "3882dd4b296cac58d2b591fc79a46af79b79e17b0a560d0be5085370664c1e01",
    "assets/failed-C9F3qdyY.png": "1852c79bdebe4771c48ca3791bccfafe85d801cca7e4e691cf19de250c6daeb2",
    "assets/failed-ClvJpPwq.webp": "a8a0a486656297568982616a99e5f1161fef963ac97f3c4e2b9a0c683eda8e18",
    "assets/failed-DYOXPdCv.webp": "02b5bccca32061ecf70724d27595ae55d858711d8904f6558bdb7530286d1b59",
    "assets/failed-OIET420N.png": "31a9d18e83d0b038ee3a9b19d9976f6510a4a7b654dde6075fd52447fa6c90b9",
    "assets/fold-BcJ8SrMe.webp": "d1fbd155d5bf2c24ba88584dbf987491b2dde5a8eba77debaf0b84e294a26cfa",
    "assets/fold-blink-Bf8XNOM2.webp": "f955130f1b174df49f1a41beca595c3f6852808ffd0e5d4bcefb937741705724",
    "assets/fold-executing-DpwLWVPu.webp": "cbb2c392f579e84b732d892e5ddfd0bbd33990ac67eccc43583433d7f46befb3",
    "assets/fold-failed-Dll-0RP1.webp": "94fa7c5b6004412b33e08c19ef7a52869436b499780bd089d00de6b4f7272951",
    "assets/fold-searching-DHXTWVCd.webp": "82e4b95a718f338bc357ce0f4a135273de6c2682ee7ae09728b97cc6417437fe",
    "assets/fold-speaking-DrazoaMx.webp": "4fff57111737e57ab1cec50821a09bb304c04b579f9277d65f593d8e36179709",
    "assets/fold-success-Cs_l24Be.webp": "2d94505a044cd9a7594d5dd29943d7fd0f54265c31395a59dc68ad52d35a9509",
    "assets/fold-thinking-CL7tIu15.webp": "ca239ca719ab0a9dbbc50b2b73f339b9116cb66228fd59ba3e1fba981419453c",
    "assets/fold-waiting-CbX7XqYT.webp": "9d58e4cff7b9bf88e311bed8bc4d922a38167139ec9b4294469ae9e01ae55e81",
    "assets/host-BtbzfLoa.js": "0ed0b54b1d80cdf45a147af7e505c9c0a4fd928fb9991e17f908af0de80579e1",
    "assets/idle-BQvg3xU8.webp": "88203851d94cd1ecbb9a443522456462d4aac45b0eb8458c99539fe74e216e44",
    "assets/idle-BpsbBRf1.png": "96574f3544cac14fc174709e8f171e7ca17e94fea168e1d4fb33c3294ac30b38",
    "assets/idle-CARpfC_5.png": "0f9fe873be8b5f2ee042c07fc3dfcc44b3d276e02eb7010946714239801c499b",
    "assets/idle-DdKoWepR.webp": "59c1901c713873dec9c748b2bc5c2bbe307b0a5ceb983c68e82798f23f44d281",
    "assets/idle-DlnFhxiC.png": "3b1acc1c6ef6b1e5db9e690b5a1aee9dd610f80ab8cc2244419a16485496d060",
    "assets/idle-O18Zf6Xe.webp": "bbf9a267f823337615a94c5af9f3db0e88b15890baf9903a34f3b6080b8822aa",
    "assets/index-Bm74ojw4.js": "d177e6cc0d72b9a18846fd17970357619d10bf9ba33953b99feac9533eeb2a20",
    "assets/index-DRm-TXaQ.js": "ed04959b0a406a35fb666b57531cbf9741590acf5198a822e09faaf14a406366",
    "assets/mcp-9a-pptLc.webp": "4d0645ce47cde339cdef9bd9103370c00fb3cdb5b265445a9b920eccd1d5074e",
    "assets/mcp-BvoRXf21.webp": "43e29e177bb99eaac44abd2750a0665ebbdfb68e3ca8db2a6dfe6c003d56dd7c",
    "assets/mcp-BvsdvoWp.png": "06a195956f49a6a31ade40e37fa95aeb17d6f322b8948a1db6c2e65c498a31b5",
    "assets/mcp-CZRj-gSb.png": "72392468bd821a74c5dd79f430371ed397d8a26b6031e269888721d4a1caa7eb",
    "assets/mcp-DhqlQD-D.webp": "c714c4e6aa046087082025fef12cb4972b2475d18ec4a57f83d918fed0c20347",
    "assets/mcp-DwEnbZt3.png": "66b6b2871f055d419e324a5c376bfb356c30fe0f6ed83b101989e161e05ecac5",
    "assets/searching-BBlWZX1N.png": "4c10892e7c557dec32b16a4290644d60336181076728073d252650b7ee5d3449",
    "assets/searching-BMfg78rf.webp": "4a72c4383abce06d1d6dc9cf3a866af85a72266763d3b6ec9d3357cfd43b1d69",
    "assets/searching-CLXRIG7Z.webp": "dfdd9f8caf7c60ce6814804d5f2c1ac55714379e35177c2bfed64be22c351496",
    "assets/searching-GzYhzUUI.png": "0c484ba1650a73ece359a7e2156d4ae2b5f087b5f3ea74192d2d096738f4f9ca",
    "assets/searching-g3PYsmk2.png": "47fa7e67d92d0454064551d343519bbc4d095e927b040518edf8109245047840",
    "assets/searching-unFXy_Uc.webp": "79d660f6174b15240d1269c21b83ec4e933e39955186d4aadf8e96271353d1f6",
    "assets/speaking-B4U4pmnu.png": "2924584b088e8a1f064bcad691ba8c500c8a34c03e2b0ee744c58ba88bb4ff48",
    "assets/speaking-BujHFeAf.webp": "4013f4c2342ba45005dcf05c7f84593f2ee6cb28f4690c366f4907a4a245a4a9",
    "assets/speaking-CHIotPOo.webp": "4e99c913136db7956f3ed782cda85cfc9337666ee20e3eaa5cb71252b08ae4cc",
    "assets/speaking-CHjftnT2.webp": "c6d4eed569dd435912ead517c95716a419216179ad83bf23d7f98728e7d12bf5",
    "assets/speaking-DeylXKoW.png": "f6529773841c07f17f084464f429bf5315146af9fd3438509fb26824602cf975",
    "assets/speaking-DkxJzwkd.png": "47d2169cbbcd505e07dc6e141eb824678c5a6374d81491da98dd4dba52f13db2",
    "assets/style-CBqVvWLn.css": "1570e9d9e49e13652f141cc54188f334e218034ffa1c1655881469b54aee8dd3",
    "assets/success-BbGYzDNL.png": "7a04aa93b81ad2c983193ba283599c01175054163974db7c7c24586e3a2c891e",
    "assets/success-BnuINRtr.png": "feb53fbae0e4c0eb1f3e07bbb6faa971c9b807e0573ab0f5e226dc36a421c24f",
    "assets/success-DWSseS1O.webp": "2543e77563670cb00152bb3ddd888fea194ad881bc0394190b584e9f6c18e1e9",
    "assets/success-DcMvIakS.webp": "a0ebd44be85207342ad2a56383b75df1b8ed33cdc90d4316c3b5a078077b34af",
    "assets/success-DeAWMMay.png": "13a8576c4ed98ab6da154438ddaa74a8bb883b954ba3335e5bab37da4d4a6ae2",
    "assets/success-xHg25grj.webp": "f189f1a0efead537a1b9a28573f72ae549d7e9809c610d11a855ad7592cb8c75",
    "assets/thinking-4dbSCv9d.png": "9b620bc433821a97c4b34c74bfc51fcd02159baa16e6314be713f012ca1cdcab",
    "assets/thinking-B-5UmupS.png": "efefa16fe98ad1f1dd7f0de4b18592142106a922c85c767b28eff138fdfd2cf8",
    "assets/thinking-BVgZNOju.webp": "a5e5e462b125aae1b34137dae7009e332f4e4ea88ccc338fc8898f18b27ded8f",
    "assets/thinking-CD2uPQrW.png": "21d417e8c900fc0d9e9497becd16236c668572b104c4c2d381087b7e17adacd5",
    "assets/thinking-QlE--R8b.webp": "0cc69e9989640cdcaadd02810c13a85eebb41d1846d91ea7e013efeabe2c916d",
    "assets/thinking-q2F84sph.webp": "cd1d10bb29854719c4d3ac864541c6b8b9d467bc86afa498902c934b1dfff454",
    "assets/waiting-BF35ilHK.webp": "15bcd1c420a41fc73d6939a7806ebee321dbf69436d135667b133b6ecc7ad33e",
    "assets/waiting-Ba3oWc1R.png": "0e03f8db54fe3681f6bb2054c29f0e4a6e43845acf2c6a705965c4cc17b9c9dc",
    "assets/waiting-CP6VK6o-.png": "51e6016befda4513f1e89ff9766ddc253923788ea771a4f96423b119f3a9e730",
    "assets/waiting-ChpYh_Dw.webp": "e83418bc737829b86ff66a7839683b5c8ee300b6260c551898bedd3a5e761fd8",
    "assets/waiting-Coj94pQj.webp": "b926b4749095efbabf22b410f73bb9bfdcda80a70f0ec49958747f2ff93c89c6",
    "assets/waiting-QqIiHIBo.png": "47028cfa1539f3ed26bc875ba3eeb4ea1492ac277ab0dbed76439e84937717cc",
    "assets/work-CM2-VZy7.svg": "8dd1a2e89b0e71d735dfe052418ea83ff046374d43a74f7288c15c63d49a2e43",
    "assets/work-CTz8puXu.svg": "a954e5249c48e909c7ae69581c1687d1858c4233234e701942202e80d335bd23",
    "assets/work-DsAvk6B8.svg": "4e0e61c5633fce8c67145832bf0d7d422ff6609542f6947a0c62562ff2544b24",
    "host.js": "9df95f7d1c213878bab559b92598097e61c3ae0b4e92fe0a239a62199177e8c8",
    "index.html": "4c8ef4a7e931f421878df967ca60ad91317942f37c233b40863433e1ccb0f149",
    "legal/DCC-Buddy-host-sources.md": "e89beec41c375208ee7e90cd2474c65acf76d82383aef66477d7e6dc1eb8e8a5",
    "legal/THIRD-PARTY-NOTICES.txt": "75d23decb44207d74a31694f8a36529bcc20c4276874ff17b952ac561a2c1fd6",
    "legal/agent-ui-LICENSE": "d65fdd984e839b976cd57e1d6a84b8ad3a1e1ee501592f7de9beea73a5f7325b"
}


class NotReady(RuntimeError):
    pass


class _Styles(HTMLParser):
    """Keep the reviewed entry's stylesheet order. Never copy its executable markup."""

    def __init__(self):
        super().__init__()
        self.files = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag != "link" or values.get("rel") != "stylesheet":
            return
        name = values.get("href") or ""
        if name.startswith("./"):
            name = name[2:]
        if not (name.startswith("assets/") and name.endswith(".css") and name in _ASSETS):
            raise NotReady("Only pinned stylesheet assets are supported")
        self.files.append(name)


def _verify_assets(root):
    seen = set()
    for item in root.rglob("*"):
        if item.is_symlink() or item.resolve() != item:
            return False
        if item.is_dir():
            continue
        name = item.relative_to(root).as_posix()
        if name == ".release-sha256":
            continue
        if name not in _ASSETS or not item.is_file() or item.stat().st_size > 128 * 1024 * 1024:
            return False
        if hashlib.sha256(item.read_bytes()).hexdigest() != _ASSETS[name]:
            return False
        seen.add(name)
    return seen == set(_ASSETS)


def packaged_entry(*, prefer_desktop=False) -> Path:
    """Resolve a verified local entry. Never discover, launch or contact Desktop here."""
    if PIN is None:
        raise NotReady("No reviewed DCC Assistant web release is pinned in this installation.")
    root = Path(__file__).resolve().parent / "_web"
    linked = root.with_name("linked-ui.sha256")
    if __package__ and os.path.lexists(str(linked)):
        from .desktop_ui import linked_entry

        return linked_entry(linked)
    # A damaged full kit is not a thin installation. Keep the offline path
    # independent of Desktop, including when inspecting a standalone kit copy.
    thin = not os.path.lexists(str(root))
    if __package__ and (prefer_desktop is True or thin):
        from .desktop_ui import cached_entry

        try:
            return cached_entry()
        except NotReady:
            if thin:
                raise
    marker = root / ".release-sha256"
    entry = root / "index.html"
    try:
        if not root.is_symlink() and not entry.is_symlink() and entry.is_file():
            if (
                root.resolve() == root
                and not marker.is_symlink()
                and marker.read_text(encoding="ascii").strip() == PIN.sha256
                and _verify_assets(root)
            ):
                return entry
    except (OSError, UnicodeError):
        pass
    raise NotReady("The pinned web bundle is missing from this installation. Reinstall the wheel.")


def packaged_assets(*, prefer_desktop=False):
    """Return a fresh pinned manifest for renderers that recheck every asset at mount."""
    entry = packaged_entry(prefer_desktop=prefer_desktop)
    try:
        data = entry.read_bytes()
    except OSError:
        raise NotReady("The reviewed host entry changed. Retry opening DCC Buddy.") from None
    if "host.js" not in _ASSETS or hashlib.sha256(data).hexdigest() != _ASSETS["index.html"]:
        raise NotReady("The reviewed host entry could not be verified")
    styles = _Styles()
    styles.feed(data.decode("utf-8"))
    styles.close()
    return entry.parent, dict(_ASSETS), tuple(styles.files)
