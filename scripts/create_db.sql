-- Creates the swaad login role and the swaad database.
-- Run ONCE, in psql, connected as the postgres user.
-- Passwords never go in this file: set it afterwards with  \password swaad

CREATE ROLE swaad LOGIN;

CREATE DATABASE swaad OWNER swaad;
