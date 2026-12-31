"""Daily: read the YNAB budget through the YNAB API (token from the YNAB_TOKEN secret),
build the net worth / cash flow / spending figures and seal them with the public key in lock.json.
Only the sealed file (ynab.enc) is written. Nothing financial is ever printed: this repo's logs are public."""
import os, sys, re, json, html, base64, datetime as dt, urllib.request
import pandas as pd

def atype(a):
    if re.search(r'Pension|SIPP|Legal & General', a): return 'Pensions'
    if re.search(r'S&S ISA', a): return 'Stocks & shares ISAs'
    if re.search(r'Cash ISA', a): return 'Cash ISAs'
    if re.search(r'Coinbase Savings', a): return 'Cash savings'   # counted as cash, not crypto
    if re.search(r'Crypto|Coinbase|Electrum|Ledger|Solflare', a): return 'Crypto'
    if re.search(r'GIA|Freetrade', a): return 'Shares (GIA)'
    if re.search(r'Personal Lending|Money lent', a): return 'Money lent'   # money lent to someone, not P2P
    if re.search(r'P2P|Lending', a): return 'Other assets'
    if re.search(r'Borrowing', a): return 'Loans'
    if re.search(r'Credit Card|AMEX', a): return 'Credit cards'
    if re.search(r'Saving|Saver|Bonds|Marcus|Roundup', a): return 'Cash savings'
    return 'Current accounts'   # no name pattern matched: flagged as a guess on the page
def guessed(a):
    return atype(a) == 'Current accounts' and not re.search(r'Current|Monzo|Starling|Revolut|Chase|Barclays|Lloyds|HSBC|Nationwide|NatWest|Santander|Halifax|First Direct|Cash|Wallet|Joint', a, re.I)
ONB = {'Current accounts', 'Credit cards', 'Cash savings', 'Cash ISAs'}

def build(r, cutoff):
    """r: columns Account, date, Payee, Category Group, Category, net"""
    r = r[(r.date <= cutoff) & ~r.Account.str.contains('JISA')].copy()
    r['Category Group/Category'] = r['Category Group'].fillna('') + ': ' + r['Category'].fillna('')
    r['type'] = r.Account.map(atype)
    r['month'] = r.date.dt.to_period('M')
    months = pd.period_range(r.month.min(), cutoff.to_period('M'), freq='M')
    bt = r.pivot_table(index='month', columns='type', values='net', aggfunc='sum').reindex(months).fillna(0).cumsum()
    bt.index = bt.index.astype(str); nw = bt.sum(axis=1)
    gains = r[r.Payee.fillna('').str.startswith('Investment Gains')].groupby('month').net.sum()
    inc = r[(r.type.isin(ONB)) & (r.Category == 'Ready to Assign')].groupby('month').net.sum()
    sp = r[(r.type.isin(ONB)) & r['Category Group'].notna() & ~r['Category Group'].isin(['Inflow', 'Savings'])]
    spend = -sp.groupby('month').net.sum()
    cf = pd.DataFrame({'income': inc, 'spending': spend, 'growth': gains}).reindex(months).fillna(0); cf.index = cf.index.astype(str)
    grp = (-sp.pivot_table(index='month', columns='Category Group', values='net', aggfunc='sum')).reindex(months).fillna(0); grp.index = grp.index.astype(str)
    cat = (-sp.pivot_table(index='month', columns='Category Group/Category', values='net', aggfunc='sum')).reindex(months).fillna(0); cat.index = cat.index.astype(str)
    bal = r.groupby(['Account', 'type']).agg(balance=('net', 'sum'), updated=('date', 'max')).reset_index()
    bal = bal[bal.balance.abs() > 0.5].sort_values('balance', ascending=False)
    rd = lambda s: [round(float(v), 2) for v in s]
    return dict(cutoff=str(cutoff.date()), months=list(bt.index), nw=rd(nw),
                bytype={c: rd(bt[c]) for c in bt.columns}, cf={k: rd(cf[k]) for k in cf.columns},
                groups={c: rd(grp[c]) for c in grp.columns},
                cats={c: rd(cat[c]) for c in cat.columns if cat[c].abs().sum() > 0},
                accounts=[dict(name=a.Account, type=a.type, balance=round(float(a.balance), 2), updated=str(a.updated.date()), guess=bool(guessed(a.Account))) for a in bal.itertuples()])

def from_api(token):
    def raw(path):
        req = urllib.request.Request('https://api.ynab.com/v1' + path, headers={'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(req, timeout=60) as resp: return json.load(resp)['data']
    # Always use your own budget, never YNAB's "last used" one (that switches to the Family Budget whenever you last opened it).
    # Your budget = the one whose name doesn't contain "family"; if there are several, the YNAB_BUDGET setting names it.
    want = os.environ.get('YNAB_BUDGET', '').strip().lower()
    budgets = [b for b in raw('/budgets')['budgets'] if (want and b['name'].strip().lower() == want) or (not want and 'family' not in b['name'].lower())]
    print('Budgets matched:', len(budgets))   # count only
    if len(budgets) != 1: sys.exit('Could not pick your own YNAB budget: ' + ('none' if not budgets else 'several') + ' matched. Set YNAB_BUDGET to its name.')
    B = '/budgets/' + budgets[0]['id']
    get = lambda path: raw(B + path)
    cats, emerg = {}, []
    for g in get('/categories')['category_groups']:
        for c in g['categories']:
            group = 'Hidden Categories' if (c.get('hidden') or g.get('hidden')) else g['name']
            name = c['name']
            if g['name'] == 'Internal Master Category' and name.startswith('Inflow'): group, name = 'Inflow', 'Ready to Assign'
            cats[c['id']] = (group, name)
            if 'emergency' in c['name'].lower() and not (c.get('hidden') or c.get('deleted')): emerg.append(c.get('balance', 0) / 1000)
    accounts = {a['id']: a['name'] for a in get('/accounts')['accounts'] if not a.get('deleted')}
    rows = []
    for t in get('/transactions?since_date=2000-01-01')['transactions']:
        if t.get('deleted') or t['account_id'] not in accounts: continue
        base = dict(Account=accounts[t['account_id']], date=t['date'], Payee=t.get('payee_name') or '',
                    Flag=t.get('flag_name') or '', Memo=t.get('memo') or '',
                    Tags=' '.join((x.get('name') or '') if isinstance(x, dict) else str(x) for x in (t.get('tags') or [])))
        subs = [s for s in (t.get('subtransactions') or []) if not s.get('deleted')]
        for s in (subs or [t]):
            g, n = cats.get(s.get('category_id'), (None, None))
            if s.get('transfer_account_id'): g = n = None
            rows.append(dict(base, **{'Category Group': g, 'Category': n, 'net': s['amount'] / 1000,
                                      'Memo': ' '.join(filter(None, [base['Memo'], s.get('memo') if s is not t else None]))}))
    df = pd.DataFrame(rows); df['date'] = pd.to_datetime(df.date)
    # Scheduled (future) transactions, used only for planned ISA payments
    sched = []
    try:
        for t in get('/scheduled_transactions')['scheduled_transactions']:
            if t.get('deleted') or t['account_id'] not in accounts: continue
            sched.append(dict(Account=accounts[t['account_id']], other=accounts.get(t.get('transfer_account_id') or '', ''),
                              next=t['date_next'], freq=t.get('frequency') or 'never', net=t['amount'] / 1000))
    except Exception as e: print('Scheduled transactions not read:', type(e).__name__)
    df.attrs['sched'] = sched
    print('Transactions from', df.date.min().year, 'to', df.date.max().year)   # years only, no figures
    df.attrs['emergency'] = round(sum(emerg), 2) if emerg else None   # money available in the Emergency Fund category (ring-fenced in the forecast)
    return df

def family_interest(token, today):
    """Your half of the interest on the joint savings account(s) in the Family budget (accounts with 'sav' in the name), by tax year, for the Tax tab.
    Interest = an inflow in a savings account that you've flagged (or memo'd) 'Interest'."""
    H = {'Authorization': 'Bearer ' + token}
    get = lambda p: json.load(urllib.request.urlopen(urllib.request.Request('https://api.ynab.com/v1' + p, headers=H), timeout=60))['data']
    fam = [b for b in get('/budgets')['budgets'] if 'family' in b['name'].lower()]
    if not fam: return {}
    B = '/budgets/' + fam[0]['id']
    accts = {a['id']: a['name'] for a in get(B + '/accounts')['accounts'] if not a.get('deleted') and re.search(r'sav', a['name'], re.I)}
    out, found = {}, False
    for t in get(B + '/transactions?since_date=2000-01-01')['transactions']:
        if t.get('deleted') or t['account_id'] not in accts or t.get('transfer_account_id') or t['amount'] <= 0: continue
        a, payee = accts[t['account_id']], t.get('payee_name') or ''
        tagtxt = ' '.join(str(t.get(k) or '') for k in ('flag_name', 'memo'))
        if not re.search(r'(?<![a-z])interest(?![a-z])', tagtxt, re.I) or re.search(r'untaxed', tagtxt, re.I): continue   # only interest you've flagged/tagged 'Interest'
        d = pd.Timestamp(t['date'])
        if d > today: continue
        y = d.year if (d.month, d.day) >= (4, 6) else d.year - 1; k = f'{y}/{str(y + 1)[2:]}'
        r = out.setdefault(k, dict(total=0.0, n=0, by={})); half = t['amount'] / 1000 / 2
        r['total'] += half; r['n'] += 1; r['by'][a + ' (your half)'] = r['by'].get(a + ' (your half)', 0) + half
        found = True
    for r in out.values(): r['total'] = round(r['total'], 2); r['by'] = {k: round(v, 2) for k, v in r['by'].items()}
    print('Family savings interest tagged "Interest" found:', 'yes' if found else 'no', '| accounts with it:', len({k for r in out.values() for k in r['by']}))   # no amounts
    return out

def family_spending(token, cutoff):
    """Spending by month from the YNAB budget whose name contains 'family' (the joint account), for the Joint spending tab.
    Categorised outflows (refunds net off), excluding transfers and money assigned (Inflow). No balances."""
    H = {'Authorization': 'Bearer ' + token}
    get = lambda p: json.load(urllib.request.urlopen(urllib.request.Request('https://api.ynab.com/v1' + p, headers=H), timeout=60))['data']
    fam = [b for b in get('/budgets')['budgets'] if 'family' in b['name'].lower()]
    if not fam: print('No family budget found.'); return None
    B = '/budgets/' + fam[0]['id']; cats = {}
    for g in get(B + '/categories')['category_groups']:
        for c in g['categories']:
            group = 'Hidden Categories' if (c.get('hidden') or g.get('hidden')) else g['name']
            if g['name'] == 'Internal Master Category': group = 'Inflow'
            cats[c['id']] = (group, c['name'])
    rows = []
    for t in get(B + '/transactions?since_date=2000-01-01')['transactions']:
        if t.get('deleted'): continue
        subs = [x for x in (t.get('subtransactions') or []) if not x.get('deleted')]
        for x in (subs or [t]):
            if x.get('transfer_account_id'): continue
            g, n = cats.get(x.get('category_id'), (None, None))
            if not g or g == 'Inflow': continue
            rows.append(dict(month=t['date'][:7], g=g, c=g + ': ' + n, net=-x['amount'] / 1000))
    if not rows: return None
    df = pd.DataFrame(rows); df = df[df.month <= str(cutoff.date())[:7]]
    months = [str(m) for m in pd.period_range(df.month.min(), cutoff.to_period('M'), freq='M')]
    gp = df.pivot_table(index='month', columns='g', values='net', aggfunc='sum').reindex(months).fillna(0)
    cp = df.pivot_table(index='month', columns='c', values='net', aggfunc='sum').reindex(months).fillna(0)
    rd = lambda s: [round(float(v), 2) for v in s]
    print('Family budget read.')   # no figures
    return dict(months=months, groups={k: rd(gp[k]) for k in gp.columns}, cats={k: rd(cp[k]) for k in cp.columns if cp[k].abs().sum() > 0})

def from_csv(path):
    r = pd.read_csv(path, encoding='utf-8-sig')
    m = lambda s: s.astype(str).str.replace('£', '').str.replace(',', '').astype(float)
    r['net'] = m(r.Inflow) - m(r.Outflow); r['date'] = pd.to_datetime(r.Date, format='%d-%m-%Y')
    return r[['Account', 'date', 'Payee', 'Category Group', 'Category', 'net']]

def is_isa(a): return 'ISA' in a and 'JISA' not in a   # your own ISAs; Junior ISAs are the children's allowance
def isa_data(df, today, sched=()):
    """Every payment into or out of your ISAs, for the ISAs tab. Only transfers count: money in from (or out to) a non-ISA account.
    Moves between ISAs are kept but marked 'move' (they don't use allowance). Interest, growth and fees are left out.
    Scheduled YNAB transactions up to the end of the current tax year are added as planned."""
    rows = []
    for r in df[df.Account.map(is_isa) & df.Payee.fillna('').str.startswith('Transfer')].itertuples():
        other = html.unescape(r.Payee.split(':', 1)[1].strip())
        kind = 'move' if is_isa(other) else 'gia' if (r.net > 0 and atype(other) == 'Shares (GIA)') else 'in' if r.net > 0 else 'out'
        rows.append([str(r.date.date()), r.Account, round(float(r.net), 2), kind, other, int(r.date > today)])
    ty_end = pd.Timestamp(today.year + (1 if (today.month, today.day) >= (4, 6) else 0), 4, 5)
    step = {'daily': ('d', 1), 'weekly': ('d', 7), 'everyOtherWeek': ('d', 14), 'every4Weeks': ('d', 28), 'monthly': ('m', 1), 'everyOtherMonth': ('m', 2),
            'every3Months': ('m', 3), 'every4Months': ('m', 4), 'twiceAYear': ('m', 6), 'yearly': ('m', 12), 'everyOtherYear': ('m', 24)}
    skipped = 0
    for t in sched:
        a, o, net = t['Account'], t['other'], t['net']
        if not o or is_isa(a) == is_isa(o): continue          # only transfers between an ISA and a non-ISA account
        if not is_isa(a): a, o, net = o, a, -net               # seen from the ISA's side
        d = pd.Timestamp(t['next']); k = step.get(t['freq']); n = 0
        if t['freq'] not in step and t['freq'] != 'never': skipped += 1; continue
        while d <= ty_end and n < 400:
            if d > today:
                kind = 'gia' if (net > 0 and atype(o) == 'Shares (GIA)') else 'in' if net > 0 else 'out'
                rows.append([str(d.date()), a, round(float(net), 2), kind, o, 1])
            if not k: break
            n += 1; d = (pd.Timestamp(t['next']) + (pd.DateOffset(days=k[1] * n) if k[0] == 'd' else pd.DateOffset(months=k[1] * n)))
    if skipped: print('Scheduled ISA payments with an unusual repeat, left out:', skipped)
    rows.sort()
    return dict(rows=rows, flex=sorted({r[1] for r in rows if 'Trading212' in r[1]}), first=str(df.date.min().date()))

def acct_tx(df, today):
    """Money paid into or out of investment accounts in the last 400 days (not growth or balance adjustments).
    The page adds anything dated after your last holdings update, so new contributions count straight away."""
    skip = r'Investment Gains|Starting Balance|Reconciliation Balance'
    x = df[df.Account.map(lambda a: atype(a) in ('Pensions', 'Stocks & shares ISAs', 'Crypto')) & (df.date <= today)
           & (df.date > today - pd.Timedelta(days=400)) & ~df.Payee.fillna('').str.contains(skip)]
    out = {}
    for r in x.itertuples(): out.setdefault(r.Account, []).append([str(r.date.date()), round(float(r.net), 2)])
    return out

def is_interest(acct, payee):
    """Interest is a non-transfer payment from the account's own provider: the payee's first word, or its initials, match the account's first word."""
    w = lambda x: re.findall(r"[A-Za-z0-9&]+", x or '')
    a, p = w(acct), w(payee)
    if not a or not p: return False
    a0 = a[0].lower()
    return p[0].lower() == a0 or ''.join(x[0] for x in p if x.lower() not in ('of', 'and', 'the')).lower() == a0
def cash_data(df, today):
    """Every cash savings account (including Cash ISAs and closed accounts) with its transactions, interest marked, for the Cash tab."""
    out = []
    for a in sorted(df.Account.unique()):
        if atype(a) not in ('Cash savings', 'Cash ISAs'): continue
        x = df[(df.Account == a) & (df.date <= today)].sort_values('date')
        tx = [[str(r.date.date()), round(float(r.net), 2), int(not str(r.Payee).startswith('Transfer') and is_interest(a, r.Payee))]
              for r in x.itertuples() if abs(r.net) > 0.001]
        if not tx: continue
        bal = round(sum(t[1] for t in tx), 2)
        out.append(dict(name=a, closed=int(abs(bal) < 0.5), tx=tx))
    return out

def ret_group(a):
    t = atype(a)
    if t == 'Cash savings': return 'Cash savings'
    if t == 'Cash ISAs': return 'Cash ISA'
    if t == 'Shares (GIA)' or (t == 'Stocks & shares ISAs' and 'Trading212' in a): return 'Individual shares'
    if t in ('Pensions', 'Stocks & shares ISAs'): return 'Funds'
    if t == 'Crypto': return 'Crypto'
def group_returns(df, today):
    """Yearly return by type (cash savings, cash ISA, individual shares, funds, crypto) over 1-10 years, for the Performance tab.
    Return = interest (cash) or 'Investment Gains and Losses' / reconciliation entries (investments), divided by the money held
    (pounds x years); each gain is measured against the time since the previous one. Contributions, employer payments and tax relief are money in."""
    G = {}
    for a, g in df[df.date <= today].sort_values('date').groupby('Account'):
        k = ret_group(a)
        if not k: continue
        p = g.Payee.fillna('')
        if k.startswith('Cash'): ret = ~p.str.startswith('Transfer') & p.map(lambda x: is_interest(a, x))
        else: ret = p.str.contains('Investment Gains|Reconciliation Balance')
        G.setdefault(k, []).append([(r.date, float(r.net), bool(f)) for r, f in zip(g.itertuples(), ret)])
    def win(tx, fr, to):
        li = lp = None
        for d, v, k in tx:
            if d > to: break
            if k:
                if d <= fr: li = d
                else: lp = d
        f2, e = fr, to
        if lp is not None: f2 = min(fr, li if li is not None else tx[0][0]); e = lp
        b = py = gain = 0.0; last = f2
        for d, v, k in tx:
            if d > e: break
            if d <= f2: b += v; continue
            py += b * (d - last).days; last = d
            if k and d > fr: gain += v
            b += v
        py += b * (e - last).days
        return gain, py / 365
    out = {}
    for k, txs in G.items():
        out[k] = {}
        for m in (12, 24, 36, 60, 120):
            fr = today - pd.DateOffset(months=m); gain = py = 0.0
            for tx in txs: a_, b_ = win(tx, fr, today); gain += a_; py += b_
            out[k][m] = dict(rate=round(gain / py * 100, 2) if py > 1 else None, gain=round(gain, 2), avg=round(py / (m / 12), 2))
    return dict(groups=out, first=str(df.date.min().date()), to=str(today.date()))

def seal(obj, lock_path, out):
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    pub = load_der_public_key(base64.b64decode(json.load(open(lock_path))['pub']))
    k, iv = AESGCM.generate_key(256), os.urandom(12)
    ct = AESGCM(k).encrypt(iv, json.dumps(obj, separators=(',', ':')).encode(), None)
    ek = pub.encrypt(k, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    b = lambda x: base64.b64encode(x).decode()
    json.dump(dict(v=2, k=b(ek), iv=b(iv), ct=b(ct)), open(out, 'w'))

if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--csv':   # local check: python update_ynab.py --csv register.csv 2026-11-08 out.json
        df = from_csv(sys.argv[2]); c = pd.Timestamp(sys.argv[3]); out = build(df, c); out['isa'] = isa_data(df, c); out['acct_tx'] = acct_tx(df, c); out['cash'] = cash_data(df, c); out['grp_ret'] = group_returns(df, c); json.dump(out, open(sys.argv[4], 'w')); sys.exit()
    token = os.environ.get('YNAB_TOKEN', '').strip()
    if not token:
        print('No YNAB_TOKEN secret set yet: nothing to do.'); sys.exit(0)
    today = pd.Timestamp(dt.date.today())
    df = from_api(token)
    data = build(df, today); data['emergency'] = df.attrs.get('emergency')
    data['isa'] = isa_data(df, today, df.attrs.get('sched', []))
    data['acct_tx'] = acct_tx(df, today)
    data['cash'] = cash_data(df, today)
    data['grp_ret'] = group_returns(df, today)
    # ISA allowance used this tax year (old summary figure; the page now works it out from data['isa']): money in minus money out (Trading 212 ISAs are flexible,
    # so withdrawals give allowance back; the others have no withdrawals). Moves between ISAs, interest, gains and future scheduled items are ignored.
    ty = pd.Timestamp(today.year if (today.month, today.day) >= (4, 6) else today.year - 1, 4, 6)
    i = df[(df.date >= ty) & (df.date <= today) & df.Account.str.contains('ISA') & ~df.Account.str.contains('JISA')
           & df.Payee.str.startswith('Transfer') & ~df.Payee.str.contains('ISA')]
    data['isa_used'] = round(float(i.net.sum()), 2); data['isa_from'] = str(ty.date())
    # Tax items by tax year, from transactions you tag (YNAB flag name, tag or memo; not the category):
    # "Taxed interest" (savings interest; "Untaxed interest" e.g. Premium Bonds is left out) and "Charity" (Gift Aid donations)
    def tagged(word, sign):
        hit = pd.Series(False, index=df.index)
        for col in ('Flag', 'Tags', 'Memo'):
            if col in df: hit |= df[col].astype(str).str.contains(r'(?<![a-z])' + word + r'(?![a-z])', case=False, regex=True)
        x = df[hit & (df.date <= today)].copy()
        x['v'] = x.net * sign
        x['ty'] = x.date.apply(lambda d: d.year if (d.month, d.day) >= (4, 6) else d.year - 1)
        out = {f'{y}/{str(y + 1)[2:]}': dict(total=round(float(g.v.sum()), 2), n=int(len(g)),
               by={k: round(float(v), 2) for k, v in g.groupby('Account').v.sum().items()}) for y, g in x.groupby('ty')}
        where = [c for c in ('Flag', 'Tags', 'Memo') if c in df and df.loc[hit, c].astype(str).str.contains(word, case=False).any()]
        print(f'"{word}" found this tax year:', 'yes' if (x.date >= ty).any() else 'no', '| tagged via:', ', '.join(where) or 'none')  # no amounts
        return out
    data['interest'] = tagged('taxed interest', 1)
    try:
        for k, r in family_interest(token, today).items():   # add your half of the joint savings interest
            m = data['interest'].setdefault(k, dict(total=0, n=0, by={}))
            m['total'] = round(m['total'] + r['total'], 2); m['n'] += r['n']; m['by'].update(r['by'])
    except Exception as e: print('Family savings interest not read:', type(e).__name__)
    data['charity'] = tagged('charity', -1)
    try: data['family'] = family_spending(token, today)
    except Exception as e: print('Family budget not read:', type(e).__name__)
    seal(data, 'lock.json', 'ynab.enc')
    print('YNAB figures sealed into ynab.enc.')   # deliberately no numbers: logs are public
