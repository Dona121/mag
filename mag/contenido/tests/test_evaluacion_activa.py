"""Evaluación que cuenta / no cuenta en resultados (`Evaluacion.activa`).

Una evaluación inactiva se sigue pudiendo diligenciar, pero queda fuera de todo lo que se
calcula o compara: dashboard interno, reporte público, IMAG, promedios por categoría,
ranking, variaciones y los informes de Reportes. Se cubre:
  - por defecto las evaluaciones nacen activas;
  - el promedio de la categoría, el IMAG y el ranking se recalculan sin la inactiva;
  - su periodo y su dependencia dejan de aparecer en los filtros si no les queda otra activa;
  - dashboard interno, reporte público y reporte de ranking no la muestran;
  - el interruptor solo lo usa el equipo administrador (el Evaluador está bloqueado);
  - el listado y la pantalla de diligenciar avisan que está inactiva.
"""
from decimal import Decimal
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from contenido.models import Dependencia, DependenciaModelo, Evaluacion, EvaluacionResultado
from contenido.views import (
    _deps_en_alcance, _periodos_con_datos, _promedios_por_pilar,
    _puntajes_por_dependencia, _ranking, _total_dependencia,
)

from .base import PASSWORD, BaseMagTestCase

D = Decimal
INACTIVA = "Dependencia Apagada"


class EvaluacionActivaTests(BaseMagTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        # Tres dependencias de la misma categoría; ponderación = puntaje x 10 / 100.
        self.evs = {}
        for nombre, puntaje in (("Secretaria de Prueba", 50), ("Alfa", 30), (INACTIVA, 100)):
            dep = self.dep if nombre == "Secretaria de Prueba" else Dependencia.objects.create(nombre=nombre)
            if dep is not self.dep:
                DependenciaModelo.objects.create(modelo=self.modelo, dependencia=dep, activo=True)
            ev = Evaluacion.objects.create(periodo=self.periodo, dependencia=dep,
                                           modelo_evaluacion=self.modelo, categoria=self.categoria)
            EvaluacionResultado.objects.create(
                evaluacion=ev, subindicador=self.sub_directo, puntaje=D(puntaje),
                ponderacion=D(puntaje) * self.sub_directo.peso / 100, observaciones="")
            self.evs[nombre] = ev

    def _inactivar(self, nombre=INACTIVA):
        Evaluacion.objects.filter(pk=self.evs[nombre].pk).update(activa=False)

    def _imag(self):
        return sum(x["promedio"] for x in
                   _promedios_por_pilar(self.categoria, self.modelo.version, self.periodo).values())

    # ------------------------------------------------------------------ cálculo
    def test_nace_activa(self):
        self.assertTrue(all(ev.activa for ev in Evaluacion.objects.all()))

    def test_promedio_categoria_e_imag_sin_la_inactiva(self):
        self.assertEqual(self._imag(), D(6))          # (5 + 3 + 10) / 3
        self._inactivar()
        self.assertEqual(self._imag(), D(4))          # (5 + 3) / 2

    def test_ranking_sin_la_inactiva(self):
        self._inactivar()
        puntajes = _puntajes_por_dependencia(self.categoria, self.modelo.version, self.periodo)
        self.assertNotIn(self.evs[INACTIVA].dependencia_id, puntajes)
        posiciones = _ranking(puntajes)
        self.assertEqual(posiciones[self.dep.pk], 1)   # sube del 2.º al 1.er puesto

    def test_desempeno_de_la_dependencia_inactiva_sin_datos(self):
        dep = self.evs[INACTIVA].dependencia
        self.assertEqual(_total_dependencia(self.periodo, dep), D(10))
        self._inactivar()
        self.assertEqual(_total_dependencia(self.periodo, dep), D(0))

    def test_periodo_y_dependencia_salen_de_los_filtros(self):
        self._inactivar()
        self.assertNotIn(self.evs[INACTIVA].dependencia,
                         _deps_en_alcance(self.categoria, self.modelo.version, self.periodo))
        self.assertIn(self.periodo, _periodos_con_datos(self.categoria, self.modelo.version, None))
        for nombre in self.evs:                       # sin evaluaciones activas: sin periodo
            self._inactivar(nombre)
        self.assertNotIn(self.periodo, _periodos_con_datos(self.categoria, self.modelo.version, None))

    # ------------------------------------------------------------------ pantallas
    def test_dashboard_interno_no_la_muestra(self):
        self._inactivar()
        q = "?categoria={}&modelo={}".format(self.categoria.pk, self.modelo.version)
        for nombre in ("dashboard_imag", "dashboard_desempeno", "dashboard_ranking",
                       "dashboard_variaciones"):
            resp = self.client.get(reverse("contenido:" + nombre) + q)
            self.assertEqual(resp.status_code, 200, nombre)
            self.assertNotIn(INACTIVA, resp.content.decode(), nombre)
        resp = self.client.get(reverse("contenido:dashboard_ranking") + q)
        self.assertIn("Alfa", resp.content.decode())  # las activas siguen

    def test_reporte_publico_no_la_muestra(self):
        self.periodo.publico = True
        self.periodo.save()
        self._inactivar()
        self.client.logout()
        q = "?categoria={}&modelo={}".format(self.categoria.pk, self.modelo.version)
        resp = self.client.get(reverse("contenido:reporte_ranking") + q)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertNotIn(INACTIVA, html)
        self.assertIn("Alfa", html)

    def test_reporte_de_ranking_sin_la_inactiva(self):
        self._inactivar()
        resp = self.client.post(reverse("contenido:reporte_generar"), {
            "modelo": self.modelo.version, "categoria": self.categoria.pk,
            "periodo": self.periodo.pk, "tipo": "ranking", "formato": "excel"})
        self.assertEqual(resp.status_code, 200)
        ws = load_workbook(BytesIO(resp.content)).worksheets[0]
        filas = [tuple(c.value for c in r) for r in ws.iter_rows(min_row=3, max_col=4)]
        self.assertEqual(filas, [("Despacho", "Secretaria de Prueba", 5.0, 1),
                                 ("Despacho", "Alfa", 3.0, 2)])

    # ------------------------------------------------------------------ interruptor
    def _cambiar(self, valor):
        return self.client.post(reverse("contenido:evaluacion_estado",
                                        args=[self.evs[INACTIVA].pk]), {"activa": valor})

    def _activa(self):
        return Evaluacion.objects.get(pk=self.evs[INACTIVA].pk).activa

    def test_admin_inactiva_y_activa(self):
        resp = self._cambiar("0")
        self.assertRedirects(resp, reverse("contenido:evaluacion_list"))
        self.assertFalse(self._activa())
        self._cambiar("0")                            # doble envío: sigue inactiva
        self.assertFalse(self._activa())
        self._cambiar("1")
        self.assertTrue(self._activa())

    def test_get_o_valor_invalido_no_cambia_nada(self):
        self.client.get(reverse("contenido:evaluacion_estado", args=[self.evs[INACTIVA].pk]))
        self._cambiar("x")
        self.assertTrue(self._activa())

    def test_evaluador_no_puede_cambiarla(self):
        self.client.logout()
        self.crear_evaluador()
        self.client.login(username="evaluador", password=PASSWORD)
        resp = self._cambiar("0")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(self._activa())
        listado = self.client.get(reverse("contenido:evaluacion_list")).content.decode()
        self.assertNotIn(reverse("contenido:evaluacion_estado", args=[self.evs[INACTIVA].pk]),
                         listado)

    def test_listado_y_diligenciar_avisan(self):
        self._inactivar()
        listado = self.client.get(reverse("contenido:evaluacion_list")).content.decode()
        self.assertIn("eval-inactiva", listado)          # fila atenuada
        self.assertIn(">Incluir</button>", listado)
        resp = self.client.get(reverse("contenido:evaluacion_diligenciar",
                                       args=[self.evs[INACTIVA].pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("<strong>no cuenta en resultados</strong>", resp.content.decode())
        activa = self.client.get(reverse("contenido:evaluacion_diligenciar",
                                         args=[self.evs["Alfa"].pk])).content.decode()
        self.assertNotIn("<strong>no cuenta en resultados</strong>", activa)
