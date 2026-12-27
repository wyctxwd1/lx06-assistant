'use strict';
'require view';
'require rpc';
'require poll';
'require ui';

const call = (method, params) => rpc.declare({
    object: 'luci.lx06', method: method, params: params, nobatch: method !== 'status', expect: { '': {} }, reject: true
});
const readState = call('status', []);
const control = call('control', ['action']);
const configure = call('configure', ['voice', 'boot']);
const checkKey = call('check_key', []);
const replaceKey = call('replace_key', ['key']);
const voices = { xiaomi:'小米原声', stella:'海星 · 女声', tide:'暗潮 · 男声' };
const labels = {
    ready:'音箱已连接', checking:'正在校验程序', connecting:'正在连接音箱',
    stopped:'服务已停止', stopping:'正在交还音箱', retry:'稍后重试连接',
    usb:'等待 U 盘挂载', missing:'找不到程序', integrity:'程序校验失败',
    memory:'可用内存不足', keys:'缺少登录凭据', config:'配置有误', failed:'音箱连接失败'
};
return view.extend({
    handleSave: null, handleSaveApply: null, handleReset: null,
    load: function() { return readState(); },
    render: function(initial) {
        const canWrite = !!L.hasViewPermission();
        const el = (tag, cls, text) => E(tag, { 'class':cls }, text);
        const state = E('strong', { 'aria-live':'polite' });
        const lead = el('div','lx-lead');
        const start = E('button', { type:'button','class':'btn cbi-button cbi-button-apply' });
        const voice = E('select', { id:'lx-voice','class':'cbi-input-select' },
            Object.keys(voices).map(k => E('option', {value:k}, voices[k])));
        const boot = E('input', { type:'checkbox',id:'lx-boot' });
        const save = E('button', { type:'button','class':'btn cbi-button cbi-button-save' }, '保存设置');
        const note = E('span', { 'aria-live':'polite' });
        const secure = window.location.protocol === 'https:';
        const keyState = E('strong', {});
        const keyNote = E('div', { 'class':'lx-note', 'aria-live':'polite' });
        const key = E('input', { type:'password', 'aria-label':'新的 DeepSeek API Key', autocomplete:'new-password',
            autocapitalize:'off', spellcheck:'false', maxlength:256, placeholder:'粘贴新 API Key', style:'max-width:100%;min-width:0;flex:1 1 14rem' });
        const check = E('button', { type:'button', 'class':'btn cbi-button' }, '验证当前密钥');
        const replace = E('button', { type:'button', 'class':'btn cbi-button cbi-button-apply' }, '验证并替换');
        const reason = { missing:'尚未配置密钥。', invalid:'请检查密钥格式。', denied:'DeepSeek 拒绝了该密钥。', limited:'请求过于频繁，请稍后再试。', network:'路由器没有连通 DeepSeek。', provider:'DeepSeek 暂时无法验证。', storage:'保存失败，请检查路由器内部存储。' };
        const stats = ['当前音色','助手进程 RSS 合计','路由器可用内存','U 盘程序'];
        const values = stats.map(() => E('strong'));
        const style = '.lx-panel{max-width:64rem;line-height:1.6}.lx-panel .lx-top{background:#103b43;color:#fff;border-radius:12px;padding:1.25rem;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:1rem}.lx-top strong{font-size:1.32rem;color:#fff}.lx-top .lx-lead{color:#d2ecec;margin-top:.3rem;max-width:39rem}.lx-panel .lx-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:.8rem;margin:1rem 0 1.6rem}.lx-panel .lx-stat{border:1px solid rgba(130,147,150,.36);padding:1rem;border-radius:10px}.lx-stat strong{display:block;font-size:1.12rem;margin-top:.4rem}.lx-panel .lx-options{display:flex;align-items:center;gap:.8rem 1.3rem;flex-wrap:wrap;margin:1.2rem 0}.lx-panel .lx-options select{width:auto;min-width:9rem}.lx-options label{display:flex;align-items:center;gap:.45rem;margin:0}.lx-panel .lx-note{opacity:.84;margin:.6rem 0;max-width:48rem}';
        let last, busy = false, dirty = false, revision = 0, stale = false;
        function buttons() {
            const blocked = !canWrite || busy || stale || !last;
            voice.disabled = boot.disabled = blocked;
            key.disabled = blocked || !secure;
            check.disabled = blocked || !last.configured;
            replace.disabled = key.disabled || !key.value.trim();
            save.disabled = blocked || !dirty;
            start.disabled = blocked || last.state === 'stopping' || (!last.running && (!last.usb || last.available < 224));
        }
        function update(s, reset) {
            if (!s || !s.ok) throw Error('status');
            last = s; stale = false;
            keyState.textContent = s.configured ? '密钥已配置' : '尚未配置密钥';
            state.textContent = labels[s.state] || '正在检查';
            start.textContent = s.running ? '停止服务' : '启动服务';
            lead.textContent = s.state === 'ready' ? '喊「小爱同学」就能开始。Mac 可以关机。' :
                !s.usb ? '请检查 U 盘是否挂载到 /mnt/usb-services。' :
                s.available < 224 && !s.running ? '启动需要至少 224 MiB 可用内存。' :
                s.state === 'failed' || s.state === 'retry' ? '请检查音箱的供电、Wi-Fi 和麦克风开关。' :
                s.running ? '连接和释放音频通道通常需要十几秒。' : '启动服务后，路由器会连接小爱音箱。';
            values[0].textContent = voices[s.current] || '—';
            values[1].textContent = s.running ? (s.rss / 1024).toFixed(1)+' MiB' : '—';
            values[2].textContent = s.available+' MiB';
            values[3].textContent = s.usb ? '已挂载' : '不可用';
            if (reset || !dirty) {
                voice.value = s.voice; boot.checked = !!s.boot;
                dirty = false;
                note.textContent = !canWrite ? '当前账户只读' : s.running && s.voice !== s.current ?
                    '音色已保存。停止再启动助手后生效。' : reset ? '已保存' : '';
            }
            buttons();
        }
        function refresh() {
            if (busy) return;
            const id = ++revision;
            return readState().then(s => { if (id === revision) update(s); }).catch(() => {
                if (id !== revision) return;
                stale = true; state.textContent = '暂时无法获取状态'; lead.textContent = '等待重新连接 LuCI。'; buttons();
            });
        }
        async function modify(fn, reset) {
            if (!canWrite || busy || stale) return;
            busy = true; revision++; buttons();
            try {
                const res = await fn();
                if (!res || !res.ok) throw Error('action');
                update(await readState(), reset);
            } catch (_) {
                ui.addNotification(null, E('p',{},'操作未确认，请核对服务状态和 U 盘。'), 'error');
            } finally { busy = false; buttons(); }
        }
        async function verify(change) {
            if (busy || !canWrite || stale || (change && !secure)) return;
            if (change && !/^sk-[a-zA-Z0-9_-]{13,253}$/.test(key.value.trim())) {
                key.value = ''; keyNote.textContent = reason.invalid; buttons(); return;
            }
            busy = true; revision++; buttons();
            keyNote.textContent = '正在请求 DeepSeek 模型列表…';
            try {
                const pending = change ? replaceKey(key.value.trim()) : checkKey();
                if (change) key.value = '';
                const result = await pending;
                if (!result || !result.ok) {
                    keyNote.textContent = ((result && reason[result.reason]) || '验证失败。') + (change ? '未替换原密钥。' : '');
                } else {
                    keyNote.textContent = change ? '验证通过，已保存。下次唤醒时使用新密钥。' : '当前密钥验证通过，已连接 DeepSeek。';
                }
            } catch (_) { keyNote.textContent = '未收到确认，请验证当前密钥。'; }
            finally { if (change) key.value = ''; busy = false; buttons(); }
            return refresh();
        }
        check.onclick = () => verify(false);
        replace.onclick = () => verify(true);
        key.oninput = () => { keyNote.textContent = ''; buttons(); };
        start.onclick = () => modify(() => control(last.running ? 'stop' : 'start'), false);
        save.onclick = () => modify(() => configure(voice.value, boot.checked ? '1' : '0'), true);
        voice.onchange = boot.onchange = () => { dirty = voice.value !== last.voice || boot.checked !== !!last.boot; note.textContent = dirty ? '尚未保存' : ''; buttons(); };
        update(initial);
        poll.add(refresh, 8);
        return E('div',{'class':'lx-panel'},[
            E('style',{},style), E('h2',{},'小爱助手'),
            el('div','lx-top',[E('div',{},[el('div','lx-id','MX8500  /  小爱音箱 Pro · LX06'),state,lead]),start]),
            el('div','lx-metrics',stats.map((label,i) => el('div','lx-stat',[E('span',{},label),values[i]]))),
            E('h3',{},'服务设置'),
            el('div','lx-options',[E('label',{'for':'lx-voice'},['朗读音色',voice]),E('label',{'for':'lx-boot'},[boot,'路由器开机时启动']),save,note]),
            el('div','lx-note','开机启动只影响下次开机。更换音色后，单独停止再启动助手即可。停止会清空临时对话，并尝试恢复音箱原有的音频设置。'),
            E('h3',{},'DeepSeek API Key'),
            el('div','lx-options',[keyState, E('span',{},'DeepSeek Flash · 云端转写'),check]),
            el('div','lx-options',[key,replace]), keyNote,
            el('div','lx-note',secure ? '此处只用于更换密钥，不回显旧值。验证使用模型列表接口，不发起对话。普通设置和留空都不会覆盖密钥。' : '请通过 HTTPS 打开 LuCI 后更换密钥。'),
            E('h3',{},'语音与隐私'),
            el('div','lx-note','小米识别首句。唤醒后检测到的后续话音片段、提问及必要上下文会发给 DeepSeek。海星和暗潮还会将朗读文本交给 DeepSeek 合成，可能产生费用。请让家人知情。'),
            el('div','lx-note','面板不显示密钥、录音或对话内容。助手启动和接管对话前检查内存，余量不足会让出资源。拔 U 盘前请先停止助手和其他使用 U 盘的服务。')
        ]);
    }
});
