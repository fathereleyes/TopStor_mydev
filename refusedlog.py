#!/usr/bin/python3
# QSD5.344: how often a refused call may write a cluster log row.  Every row is a log/ key, a notification and a sync/log request
# that each member has to apply, and none of these calls needs a valid login: without a limit any client kept the cluster
# "not in sync" (an expired token polled 3 times a second left 53716 requests).
#   due(code, client, user)  ''  = do not log this call (it is counted)
#                            who = log it with this text; the calls counted since the last row are added: 'admin,57_more'
# The first FREE[code] refusals of one client and user are logged at once, then one row per WINDOW.  Whatever the clients
# send, a code gets at most BUDGET rows per WINDOW and the table holds at most MAXKEYS entries.
# The API behind the web server sees one client address for all browsers: the user name is part of the key for that reason.
import threading
from time import monotonic

WINDOW = 600                 # seconds
BUDGET = 20                  # rows per code and WINDOW, all clients together
MAXKEYS = 500
FREE = {'Lognfa0': 5}        # failed logins: each of the first 5 has its own row; the other codes: 1

_lock = threading.Lock()
_seen = {}                   # (code, client, user) -> [times of its rows, calls not logged since the last row]
_rows = {}                   # code -> times of its rows
_rest = {}                   # code -> calls not logged that have no entry of their own

def _recent(times, now):
 return [t for t in times if t > now-WINDOW]

def _makeroom(now):
 for key in [k for k, e in _seen.items() if not _recent(e[0], now)]:
  _rest[key[0]] = _rest.get(key[0], 0)+_seen.pop(key)[1]

def due(code, client, user=''):
 key = (code, str(client)[:64], str(user)[:64])
 who = key[2] or 'unknown_from_'+key[1]
 now = monotonic()
 with _lock:
  _rows[code] = _recent(_rows.get(code, []), now)
  entry = _seen.get(key)
  if entry is None:
   if len(_seen) >= MAXKEYS:
    _makeroom(now)
   if len(_rows[code]) >= BUDGET or len(_seen) >= MAXKEYS:
    _rest[code] = _rest.get(code, 0)+1
    return ''
   entry = _seen[key] = [[], 0]
  entry[0] = _recent(entry[0], now)
  if len(entry[0]) >= FREE.get(code, 1) or len(_rows[code]) >= BUDGET:
   entry[1] += 1
   return ''
  more = entry[1]+_rest.pop(code, 0)
  entry[0].append(now)
  entry[1] = 0
  _rows[code].append(now)
 return who+(','+str(more)+'_more' if more else '')
