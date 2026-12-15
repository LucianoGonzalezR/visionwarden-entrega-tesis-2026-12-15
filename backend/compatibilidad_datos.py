"""Acceso a datos de instalaciones anteriores durante la actualización de marca.

Solo este módulo reconoce nombres históricos; las instalaciones nuevas usan VisionWarden.
No copia bases ni cambia referencias de credenciales de Windows.
"""
import os
from pathlib import Path


def database_path(directory):
    directory=Path(directory)
    current=directory/'visionwarden.sqlite3'
    previous=directory/'fallguard.sqlite3'
    return current if current.exists() or not previous.exists() else previous


def environment_value(name,default=''):
    if name.startswith('FALLGUARD_'):
        name='VISIONWARDEN_'+name[len('FALLGUARD_'):]
    value=os.getenv(name)
    if value is None and name.startswith('VISIONWARDEN_'):
        value=os.getenv('FALLGUARD_'+name[len('VISIONWARDEN_'):])
    return default if value is None else value
