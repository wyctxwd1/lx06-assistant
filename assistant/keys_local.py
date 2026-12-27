"""Local credentials. Never read secrets from command line or print them."""
import getpass, os, pathlib, tempfile, sys, stat
HOME = pathlib.Path.home()/".config"/"lx06-home"
NAMES = {"deepseek":"DeepSeek", "doubao":"豆包语音合成 2.0（新版控制台 API Key）"}

def get(name):
    assert name in NAMES
    f=HOME/(name+".key")
    if not f.exists(): return ""
    if f.is_symlink() or f.stat().st_uid!=os.getuid() or stat.S_IMODE(f.stat().st_mode)&0o077:
        raise ValueError("密钥文件权限不安全，请用设置工具重新保存。")
    return f.read_text().strip()

def save(name,val):
    assert name in NAMES
    val=val.strip()
    if not (12<=len(val)<=512 and val.isascii() and val.isprintable() and not any(c.isspace() for c in val)):
        raise ValueError("格式不对，请只粘贴 API Key。")
    if name=="deepseek" and not val.startswith("sk-"):
        raise ValueError("DeepSeek API Key 应以 sk- 开头。")
    if name=="doubao" and val==get("deepseek"):
        raise ValueError("两个平台需要不同的密钥。")
    HOME.mkdir(mode=0o700,parents=True,exist_ok=True)
    if HOME.is_symlink() or HOME.stat().st_uid!=os.getuid(): raise ValueError("配置目录异常。")
    HOME.chmod(0o700)
    with tempfile.NamedTemporaryFile(mode="w",dir=HOME,delete=False) as tmp:
        tmp.write(val)
    os.replace(tmp.name,HOME/(name+".key"))

def configure():
    if not sys.stdin.isatty(): raise SystemExit("请在终端里打开设置工具。")
    print("小爱助手 · 本机密钥设置\n输入时不会显示字符，不需要的项目直接按回车。输入 DELETE 可删除对应密钥。")
    print("保存在 Mac 的 ~/.config/lx06-home/，仅当前用户可读写，未加密。不会写入音箱、路由器或聊天记录。")
    for n in ("deepseek",):
        label=NAMES[n]
        while True:
            v=getpass.getpass(label+"  ›  ").strip()
            if not v: break
            if v=="DELETE":
                (HOME/(n+".key")).unlink(missing_ok=True)
                print("已删除。")
                break
            try: save(n,v)
            except ValueError as exc: print(exc); continue
            print("已保存。")
            break
    print("设置完毕。可关闭此窗口。")
if __name__=="__main__": configure()
