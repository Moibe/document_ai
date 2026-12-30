"""Pruebas sin red de las iniciales del nombre en INE, con datos ficticios.

    python probar_ine.py
"""
import sys
import unittest

import ine


def credencial(nombre, iniciales, clave=None, paterno="MORENO", materno="SANCHEZ"):
    """Frente ficticio. `iniciales` son las 6 que codifica la CURP (paterno, materno y
    nombre, letra y consonante de cada uno); la clave de elector lleva las mismas salvo
    que se pase `clave`."""
    p, pc, m, mc, n, nc = iniciales
    curp = f"{p}O{m}{n}800412MJC{pc}{mc}{nc}0"
    curp += str(ine.digito_verificador_curp(curp))
    return {"apellido_paterno": paterno, "apellido_materno": materno, "nombre": nombre, "curp": curp,
            "clave_elector": f"{clave or iniciales}80041214M100", "fecha_nacimiento": "12/04/1980", "sexo": "M"}


def de_iniciales(frente):
    v = ine.validar(frente, {})
    return [d for d in v["discrepancias"] if d.startswith(("nombre", "clave_elector vs"))]


class Iniciales(unittest.TestCase):
    CASOS = (("MARÍA DEL CARMEN", "MRSNCR"), ("MA. DEL CARMEN", "MRSNCR"), ("MA.DEL CARMEN", "MRSNCR"),
             ("M. DEL ROSARIO", "MRSNRS"), ("MA. DE LOS ANGELES", "MRSNAN"), ("MARÍA DE LA LUZ", "MRSNLZ"),
             ("JOSÉ DE JESÚS", "MRSNJS"), ("MARÍA VALENTINA", "MRSNVL"), ("CARMEN", "MRSNCR"), ("MARÍA", "MRSNMR"))

    def test_nombre_correcto_no_se_acusa(self):
        for nombre, iniciales in self.CASOS:
            with self.subTest(nombre):
                self.assertEqual(de_iniciales(credencial(nombre, iniciales)), [])

    def test_sin_curp_se_compara_con_la_clave(self):
        for nombre, iniciales in self.CASOS:
            with self.subTest(nombre):
                frente = credencial(nombre, iniciales)
                del frente["curp"]
                v = ine.validar(frente, {})
                self.assertIn("clave_elector vs nombre (iniciales)", v["coincidencias"])

    def test_nombre_equivocado_se_sigue_acusando(self):
        for nombre in ("MARÍA DEL ROSARIO", "MARÍA DE LOS ANGELES", "MARÍA VALENTINA"):
            with self.subTest(nombre):
                malas = de_iniciales(credencial(nombre, "MRSNCR"))
                self.assertEqual(len(malas), 1, malas)
        # El mensaje muestra la regla de la CURP, no las iniciales de la partícula.
        self.assertIn("'MRSNRS'", de_iniciales(credencial("MARÍA DEL ROSARIO", "MRSNCR"))[0])

    def test_clave_y_curp_distintas(self):
        self.assertEqual(len(de_iniciales(credencial("MARÍA DEL CARMEN", "MRSNCR", clave="MRSNRS"))), 1)

    def test_apellido_compuesto(self):
        self.assertEqual(de_iniciales(credencial("MARÍA DE LA LUZ", "CRSNLZ", paterno="DE LA CRUZ")), [])


if __name__ == "__main__":
    sys.exit(not unittest.main(exit=False).result.wasSuccessful())
