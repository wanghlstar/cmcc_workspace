"""Account/realm scoped reusable credentials, not cached business responses."""
import base64
from copy import deepcopy
from http.cookiejar import Cookie
import json
import re
import secrets
from threading import RLock
import time
from weakref import WeakValueDictionary


class _WeakRLock:
    __slots__ = ('_lock', '__weakref__')

    def __init__(self):
        self._lock = RLock()

    def __enter__(self):
        return self._lock.__enter__()

    def __exit__(self, exc_type, exc, tb):
        return self._lock.__exit__(exc_type, exc, tb)

    def acquire(self, *args, **kwargs):
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        return self._lock.release()


def token_expiry(token):
    """An HTTPS-issued JWT's exp is an expiry hint, not signature validation."""
    parts = token.split('.') if isinstance(token,str) else []
    if len(parts) != 3:return None
    try:
        value = json.loads(base64.urlsafe_b64decode(parts[1]+'='*(-len(parts[1])%4)))
    except (ValueError,UnicodeError):
        return None
    expiry = value.get('exp') if isinstance(value,dict) else None
    return expiry if isinstance(expiry,(int,float)) and not isinstance(expiry,bool) else None


class CredentialCache:
    def __init__(self, storage=None, *, now=time.time):
        self.storage, self.now = storage, now
        self.entries, self.locks, self.lock = {}, WeakValueDictionary(), RLock()
        self.failures = {}
        self._global_gen = 0
        self._login_gen = {}
        self._scope_gen = {}
        self._key_gen = {}

    @staticmethod
    def account(snapshot):
        return snapshot.get('id') or snapshot['phone']

    def _key_lock(self, scope, login_id):
        key = (scope, login_id)
        with self.lock:
            lock = self.locks.get(key)
            if lock is None:
                lock = _WeakRLock()
                self.locks[key] = lock
            return lock

    def _forget_token(self, scope, login_id):
        with self.lock:
            return (
                self._global_gen,
                self._login_gen.get(login_id, 0),
                self._scope_gen.get(scope, 0),
                self._key_gen.get((scope, login_id), 0),
            )

    def peek(self, scope, snapshot):
        """Read the bound record for maintenance, including its known expiry."""
        key = scope,self.account(snapshot)
        with self.lock:
            if key not in self.entries:
                self.entries[key] = self.storage.load_credentials(*key) if self.storage else None
            saved = self.entries[key]
            if saved and saved['phone'] == snapshot['phone']:
                return deepcopy(saved)
        return None

    def load(self, scope, snapshot):
        saved=self.peek(scope,snapshot)
        return saved if saved and (saved['expires_at'] is None or saved['expires_at']>self.now()) else None

    def install(self,scope,snapshot,client,data,*,expiry_cookies,expected_generation=None,replace_identity=True):
        """Atomically apply a separately verified identity, retaining old data on conflict."""
        key=scope,self.account(snapshot)
        gen=self._forget_token(*key)
        with self._key_lock(*key):
            previous=self.peek(scope,snapshot)
            if (previous['generation'] if previous else None)!=expected_generation:
                return None
            cookies=[{'name':c.name,'value':c.value,'domain':c.domain,'path':c.path,'secure':c.secure,
                'domain_specified':c.domain_specified,'domain_initial_dot':c.domain_initial_dot,
                'path_specified':c.path_specified,'expires':c.expires,'rest':c._rest} for c in client.cookies.jar]
            saved={'phone':snapshot['phone'],'data':deepcopy(data),'cookies':cookies,'headers':{},
                'expires_at':self._expiry(cookies,{},expiry_cookies),'expiry_cookies':list(expiry_cookies),
                'generation':previous['generation'] if previous and not replace_identity else secrets.token_hex(12),
                'created_at':previous['created_at'] if previous and not replace_identity else self.now()}
            with self.lock:
                if self._forget_token(*key)!=gen:
                    return None
                if self.storage:self.storage.save_credentials(*key,saved)
                self.entries[key]=saved
                self.failures.pop(key,None)
            return deepcopy(saved)

    def discard(self,scope,snapshot,*,expected_generation):
        key=scope,self.account(snapshot)
        with self._key_lock(*key), self.lock:
            saved=self.peek(scope,snapshot)
            if saved is None or saved['generation']!=expected_generation:return False
            if self.storage:self.storage.delete_credentials(login_id=key[1],scope=scope)
            self.entries.pop(key,None)
            return True

    def clone_scope(self, source_scope, target_scope, snapshot):
        """Copy an existing valid credential from source_scope to target_scope unless forgotten."""
        login_id = self.account(snapshot)
        key = target_scope, login_id
        with self.lock:
            gen = self._forget_token(*key)
            source_gen = self._forget_token(source_scope, login_id)
        with self._key_lock(*key):
            if self._forget_token(*key) != gen:
                return None
            existing = self.load(target_scope, snapshot)
            if existing is not None:
                return existing
            if self._forget_token(source_scope, login_id) != source_gen:
                return None
            source = self.load(source_scope, snapshot)
            if source is None:
                return None
            with self.lock:
                if self._forget_token(*key) != gen or self._forget_token(source_scope, login_id) != source_gen:
                    return None
                current_source = self.entries.get((source_scope, login_id))
                if current_source is None or current_source['generation'] != source['generation']:
                    return None
                if self.storage:
                    self.storage.save_credentials(*key, source)
                self.entries[key] = source
                self.failures.pop(key, None)
                return deepcopy(source)

    @staticmethod
    def _expiry(cookies, headers, names=None, excluded=None):
        relevant=[cookie for cookie in cookies if cookie['name'] not in (excluded or ())
                  and (names is None or cookie['name'] in names)]
        expiries=[token_expiry(cookie['value']) for cookie in relevant]
        expiries += [cookie['expires'] for cookie in relevant if names is not None or re.search('session|token|ticket',cookie['name'],re.I)]
        expiries += [token_expiry(value.removeprefix('Bearer ')) for value in headers.values()]
        return min((value for value in expiries if value is not None),default=None)

    def connect(self, scope, snapshot, client, initialize, *, headers=(), aliases=(), expiry_cookies=None,
                expiry_excluded_cookies=None):
        """Coalesce bootstrap only; each caller keeps its own operation session."""
        key = scope,self.account(snapshot)
        requested_at = time.monotonic()
        gen = self._forget_token(*key)
        with self._key_lock(*key):
            if expiry_cookies is not None or expiry_excluded_cookies is not None:
                with self.lock:
                    if self._forget_token(*key) == gen:
                        if key not in self.entries:self.entries[key]=self.storage.load_credentials(*key) if self.storage else None
                        previous=self.entries[key]
                        policy={}
                        if expiry_cookies is not None:policy['expiry_cookies']=list(expiry_cookies)
                        if expiry_excluded_cookies is not None:policy['expiry_excluded_cookies']=list(expiry_excluded_cookies)
                        if previous and previous['phone']==snapshot['phone'] and any(previous.get(k)!=v for k,v in policy.items()):
                            previous={**previous,**policy}
                            previous['expires_at']=self._expiry(previous['cookies'],previous['headers'],
                                previous.get('expiry_cookies'),previous.get('expiry_excluded_cookies'))
                            if self.storage:self.storage.save_credentials(*key,previous)
                            self.entries[key]=previous
            saved = self.load(scope,snapshot)
            if not saved and aliases:
                with self.lock:
                    compatible = [value for alias in aliases if alias != scope
                                  if (value := self.load(alias, snapshot))]
                    if compatible:
                        saved = max(compatible, key=lambda value: value['created_at'])
                        if self._forget_token(*key) == gen:
                            if self.storage:self.storage.save_credentials(*key,saved)
                            self.entries[key] = deepcopy(saved)
            if saved:
                client.headers.update(saved['headers'])
                for value in saved['cookies']:
                    if value['expires'] is not None and value['expires'] <= self.now():continue
                    client.cookies.jar.set_cookie(Cookie(0,value['name'],value['value'],None,False,
                        value['domain'],value.get('domain_specified',bool(value['domain'])),
                        value.get('domain_initial_dot',value['domain'].startswith('.')),
                        value['path'],value.get('path_specified',True),
                        value['secure'],value['expires'],value['expires'] is None,None,None,value.get('rest',{})))
            else:
                with self.lock:
                    failed = self.failures.get(key)
                if failed and failed[0] >= requested_at:
                    raise failed[1]
                try:
                    data = initialize()
                except Exception as error:
                    with self.lock:
                        if self._forget_token(*key) == gen:
                            self.failures[key] = time.monotonic(),error
                    raise
                cookies = [{'name':c.name,'value':c.value,'domain':c.domain,'path':c.path,'secure':c.secure,
                            'domain_specified':c.domain_specified,'domain_initial_dot':c.domain_initial_dot,
                            'path_specified':c.path_specified,'expires':c.expires,'rest':c._rest} for c in client.cookies.jar]
                selected = {k:client.headers[k] for k in headers if k in client.headers}
                saved = {'phone':snapshot['phone'],'data':data,'cookies':cookies,'headers':selected,
                    'expires_at':self._expiry(cookies,selected,expiry_cookies,expiry_excluded_cookies),
                    'generation':secrets.token_hex(12),'created_at':self.now()}
                if expiry_cookies is not None:saved['expiry_cookies']=list(expiry_cookies)
                if expiry_excluded_cookies is not None:saved['expiry_excluded_cookies']=list(expiry_excluded_cookies)
                # Do not invent a lifetime for opaque tokens or session cookies.
                with self.lock:
                    if self._forget_token(*key) == gen:
                        self.failures.pop(key,None)
                        if self.storage:self.storage.save_credentials(*key,saved)
                        self.entries[key] = saved
            client._credential_binding = (scope,snapshot,initialize,tuple(headers),saved['generation'])
            client._credential_expiry_cookies=saved.get('expiry_cookies')
            client._credential_expiry_excluded_cookies=saved.get('expiry_excluded_cookies')
            client._credential_data = deepcopy(saved['data'])
            return deepcopy(saved['data'])

    def invalidate(self, client):
        binding = getattr(client, '_credential_binding', None)
        if binding is None:
            return
        scope,snapshot,_,_,generation = binding
        key = scope,self.account(snapshot)
        with self._key_lock(*key), self.lock:
            current = self.entries.get(key)
            if current and current['generation'] == generation:
                if self.storage:self.storage.delete_credentials(login_id=key[1],scope=scope)
                self.entries.pop(key,None)

    def sync(self, client, *, data=None):
        """Persist server-rotated cookies for the same established auth generation."""
        binding = getattr(client, '_credential_binding', None)
        if binding is None:
            return
        scope,snapshot,_,headers,generation = binding
        key = scope,self.account(snapshot)
        with self._key_lock(*key), self.lock:
            saved = self.entries.get(key)
            if saved is None or saved['generation'] != generation:
                return
            cookies = [{'name':c.name,'value':c.value,'domain':c.domain,'path':c.path,'secure':c.secure,
                        'domain_specified':c.domain_specified,'domain_initial_dot':c.domain_initial_dot,
                        'path_specified':c.path_specified,'expires':c.expires,'rest':c._rest} for c in client.cookies.jar]
            selected = {name:client.headers[name] for name in headers if name in client.headers}
            current_data = deepcopy(saved['data'] if data is None else data)
            if cookies == saved['cookies'] and selected == saved['headers'] and current_data == saved['data']:
                return
            updated = {**saved,'cookies':cookies,'headers':selected,'data':current_data,
                       'expires_at':self._expiry(cookies,selected,saved.get('expiry_cookies'),saved.get('expiry_excluded_cookies'))}
            if self.storage:self.storage.save_credentials(*key,updated)
            self.entries[key] = updated
            client._credential_data = deepcopy(current_data)

    def recover(self, client):
        """One recovery after an explicit auth rejection of a read-only request."""
        if getattr(client,'_credential_recovered',False):return False
        client._credential_recovered = True
        binding = getattr(client, '_credential_binding', None)
        if binding is None:
            return False
        scope,snapshot,initialize,headers,_ = binding
        self.invalidate(client)
        client.cookies.clear()
        for header in headers:client.headers.pop(header,None)
        self.connect(scope,snapshot,client,initialize,headers=headers,expiry_cookies=getattr(client,'_credential_expiry_cookies',None),
                     expiry_excluded_cookies=getattr(client,'_credential_expiry_excluded_cookies',None))
        return True

    def forget(self, login_id=None, *, scope=None):
        with self.lock:
            if login_id is None and scope is None:
                self._global_gen += 1
            elif login_id is not None and scope is None:
                self._login_gen[login_id] = self._login_gen.get(login_id, 0) + 1
            elif login_id is None and scope is not None:
                self._scope_gen[scope] = self._scope_gen.get(scope, 0) + 1
            else:
                key = (scope, login_id)
                self._key_gen[key] = self._key_gen.get(key, 0) + 1
            if self.storage:self.storage.delete_credentials(login_id=login_id,scope=scope)
            self.entries = {key:value for key,value in self.entries.items()
                            if not ((login_id is None or key[1] == login_id) and (scope is None or key[0] == scope))}
            self.failures = {key:value for key,value in self.failures.items()
                            if not ((login_id is None or key[1] == login_id) and (scope is None or key[0] == scope))}
