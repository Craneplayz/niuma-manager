"""Authenticated personal backup API. Only workspace tasks and timetables are portable."""
import backup_format
import task_operations
import timetable


def route(handler, db, uid, path, body, Error):
    if path != '/api/backup/export':
        return False
    if handler.command != 'POST':
        raise Error(405, '备份操作请使用 POST')
    if set(body) != {'owner'}:
        raise Error(400, '请仅提交当前账号标识')
    if body['owner'] != uid:
        raise Error(409, '账号已切换，请重新打开备份面板')
    db.execute('BEGIN')
    tasks = task_operations.workspace(db, uid)
    tables = timetable.read(db, uid)
    db.commit()
    handler.reply(200, backup_format.export(tasks['value'], tables['value'], Error))
    return True
