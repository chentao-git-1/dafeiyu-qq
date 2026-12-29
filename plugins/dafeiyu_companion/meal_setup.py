"""Private server settings. The only write entry point is local stdin over SSH."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

if __package__:
    from . import meal_gateway as gateway, pocket
else:
    import meal_gateway as gateway
    import pocket

ROOT = Path('/AstrBot/data/plugin_data/dafeiyu_companion/meals')


def directory(root):
    root.mkdir(mode=0o700, exist_ok=True, parents=True)
    if root.is_symlink() or (os.name == 'posix' and root.stat().st_mode & 0o077):
        raise PermissionError


def read(root, brand):
    if brand not in gateway.URLS:
        return None
    path = root / (brand + '.json')
    try:
        if path.is_symlink() or (os.name == 'posix' and path.stat().st_mode & 0o077):
            return None
        cfg = json.loads(path.read_text(encoding='utf-8'))
        return cfg if cfg.get('brand') == brand and cfg.get('token') and cfg.get('pin') else None
    except (OSError, ValueError, AttributeError):
        return None


def enabled(root):
    return tuple(b for b in gateway.URLS if read(root, b))


def save(root, cfg):
    directory(root)
    fd, name = tempfile.mkstemp(dir=root, prefix='.setting-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, root / (cfg['brand'] + '.json'))
    finally:
        Path(name).unlink(missing_ok=True)


async def setup(request, root=ROOT):
    action = request.get('action')
    if action in ('wallet_start','wallet_rate','wallet_view','wallet_reconcile'):
        try:
            return dict(enabled=enabled(root), **pocket.admin(root, request))
        except pocket.WalletError as exc:
            raise gateway.Problem(str(exc)) from None
    if action == 'status':
        return dict(enabled=enabled(root))
    brand = request.get('brand')
    if brand not in gateway.URLS:
        raise gateway.Problem('请选择平台。')
    if action == 'remove':
        directory(root)
        (root / (brand + '.json')).unlink(missing_ok=True)
        return dict(enabled=enabled(root))
    if action not in ('list', 'save'):
        raise gateway.Problem('不支持的操作。')
    token = str(request.get('token', '')).strip()
    if token.lower().startswith('bearer '):
        token = token[7:].strip()
    cfg = dict(brand=brand, token=token, revision=secrets.token_hex(16))
    if brand == 'luckin':
        try:
            lon, lat = float(request['longitude']), float(request['latitude'])
            if not (70 < lon < 140 and 0 < lat < 56):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            raise gateway.Problem('请填写正确的经度、纬度，注意先经度后纬度。') from None
        cfg.update(longitude=lon, latitude=lat)
        if request.get('deptName'):
            cfg['deptName'] = gateway.label(request['deptName'], 40)
    async with asyncio.timeout(40):
        async with gateway.connect(cfg) as api:
            if action == 'list':
                return dict(options=await gateway.destinations(api, cfg))
            cfg.update(id=request.get('id'), pin=request.get('pin'))
            await gateway.destination(api, cfg)
            if brand == 'luckin':
                if request.get('pickup') is not True:
                    raise gateway.Problem('启用前请确认瑞幸仅支持到店自提。')
                cfg['pickup'] = True
            else:
                cfg['alias'] = gateway.label(request.get('alias') or '已选地址', 12)
                shops = await api.read('delivery-query-stores', addressId=cfg['id'], beType=2)
                if not any(s.get('storeCode') for s in gateway.rows(shops, 'stores', 'storeList')):
                    raise gateway.Problem('这个地址暂时没有可配送的麦当劳，请换地址或在营业时重试。')
    save(root, cfg)
    return dict(enabled=enabled(root))


if __name__ == '__main__':
    import logging
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        payload = json.loads(sys.stdin.buffer.read(32768))
        response = dict(ok=True, **asyncio.run(setup(payload)))
    except Exception as exc:
        response = dict(ok=False, error=gateway.explanation(exc) or '平台验证未完成，请检查授权、网络和门店信息。')
    print(json.dumps(response, ensure_ascii=True))
