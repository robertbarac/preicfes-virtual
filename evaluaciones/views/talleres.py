from django.urls import reverse_lazy
from django.views.generic import CreateView, UpdateView, DetailView
from ..models.talleres import Taller
from ..forms import TallerForm
from curriculo.views.mixins import HistorialMixin, ProgramaVisibilidadMixin
from django.contrib.auth.mixins import LoginRequiredMixin


# ─── Helper: agrupar preguntas por su bloque de contexto ─────────────────────
def agrupar_por_bloque(items_con_pregunta, get_pregunta=lambda x: x):
    """
    Agrupa una lista de items en bloques de contexto.
    items_con_pregunta: iterable (ej: PreguntaTaller o dicts con clave 'pregunta')
    get_pregunta: callable que extrae el objeto Pregunta del item.
    Retorna lista de {'bloque': BloqueContexto|None, 'items': [...]}
    """
    grupos = []
    bloque_actual = "INICIO"  # centinela diferente a None
    global_counter = 1
    for item in items_con_pregunta:
        pregunta = get_pregunta(item)
        bloque = pregunta.bloque_contexto
        if bloque != bloque_actual:
            bloque_actual = bloque
            grupos.append({'bloque': bloque, 'items': []})
            
        if isinstance(item, dict):
            item['numero_global'] = global_counter
        else:
            item.numero_global = global_counter
            
        grupos[-1]['items'].append(item)
        global_counter += 1
    return grupos

from .mixins import DocenteOStaffPermissionMixin, es_personal_docente_o_staff

class TallerCreateView(DocenteOStaffPermissionMixin, HistorialMixin, CreateView):
    model = Taller
    form_class = TallerForm
    template_name = 'evaluaciones/taller_form.html'
    
    def get_initial(self):
        initial = super().get_initial()
        modulo_id = self.request.GET.get('modulo')
        if modulo_id:
            initial['modulo'] = modulo_id
        return initial

    def get_success_url(self):
        return reverse_lazy('curriculo:programa_list')

class TallerUpdateView(DocenteOStaffPermissionMixin, HistorialMixin, UpdateView):
    model = Taller
    form_class = TallerForm
    template_name = 'evaluaciones/taller_form.html'
    
    def get_success_url(self):
        return reverse_lazy('curriculo:programa_list')

class TallerDetailView(LoginRequiredMixin, ProgramaVisibilidadMixin, DetailView):
    model = Taller
    template_name = 'evaluaciones/taller_detail.html'
    context_object_name = 'taller'

    def _resolver_programa(self):
        self.taller = self.get_object()
        return self.taller.modulo.ciclo.programa if (self.taller.modulo and self.taller.modulo.ciclo) else None

    def _resolver_ciclo(self):
        return self.taller.modulo.ciclo if (self.taller.modulo and self.taller.modulo.ciclo) else None

    def _resolver_modulo(self):
        return self.taller.modulo

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['puede_editar'] = es_personal_docente_o_staff(self.request.user)
        if self.request.user.is_authenticated:
            from ..models.talleres import IntentoTaller
            intentos = IntentoTaller.objects.filter(
                taller=self.object, 
                usuario=self.request.user
            ).order_by('-fecha_fin', '-fecha_inicio')
            context['intentos'] = intentos
            context['puede_intentar'] = (intentos.count() < self.object.intentos_permitidos) or context['puede_editar']
        else:
            context['intentos'] = []
            context['puede_intentar'] = False
        return context

from django.shortcuts import redirect, get_object_or_404
from django.views import View
from django.contrib import messages
from django.views.generic import TemplateView
from ..models.banco import Pregunta

class TallerPreguntaManageView(DocenteOStaffPermissionMixin, TemplateView):
    template_name = 'evaluaciones/taller_preguntas.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        context['taller'] = taller
        
        # Preguntas ya asignadas
        asignadas_ids = taller.preguntas_taller.values_list('pregunta_id', flat=True)
        context['preguntas_asignadas'] = taller.preguntas_taller.select_related('pregunta').all()
        
        # Resolver tema del taller: si no tiene tema asignado pero ya tiene preguntas con tema, asociarlo automáticamente
        taller_tema = taller.tema
        if not taller_tema:
            primera_con_tema = taller.preguntas_taller.select_related('pregunta__tema').filter(pregunta__tema__isnull=False).first()
            if primera_con_tema and primera_con_tema.pregunta.tema:
                taller_tema = primera_con_tema.pregunta.tema
                taller.tema = taller_tema
                taller.save(update_fields=['tema'])

        # Filtros del buscador
        q = self.request.GET.get('q', '').strip()
        
        # Si 'tema' no fue enviado explícitamente en el GET, colocar por defecto el tema del taller
        if 'tema' in self.request.GET:
            tema_id = self.request.GET.get('tema', '').strip()
        elif taller_tema:
            tema_id = str(taller_tema.id)
        else:
            tema_id = ''
        
        # Preguntas disponibles en el banco (excluyendo las ya asignadas)
        disponibles = Pregunta.objects.exclude(id__in=asignadas_ids).select_related('tema', 'tema__materia')
        
        if q:
            disponibles = disponibles.filter(enunciado__icontains=q)
            
        if tema_id:
            disponibles = disponibles.filter(tema_id=tema_id)
            
        context['preguntas_disponibles'] = disponibles
        context['q_val'] = q
        context['tema_val'] = tema_id
        
        from curriculo.models.core import Tema
        context['temas_filtro'] = Tema.objects.select_related('materia').all().order_by('materia__nombre', 'nombre')
        
        return context

    def post(self, request, *args, **kwargs):
        taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        action = request.POST.get('action')
        pregunta_id = request.POST.get('pregunta_id')
        tema_id = request.POST.get('tema') or request.GET.get('tema', '')
        q = request.POST.get('q') or request.GET.get('q', '')
        
        from django.urls import reverse
        
        def _get_redirect():
            redirect_url = reverse('evaluaciones:taller_preguntas_manage', kwargs={'pk': taller.pk})
            params = []
            param_tema = tema_id or (str(taller.tema_id) if taller.tema_id else '')
            if param_tema:
                params.append(f"tema={param_tema}")
            if q:
                params.append(f"q={q}")
            if params:
                redirect_url += "?" + "&".join(params)
            return redirect(redirect_url)

        if not pregunta_id:
            return _get_redirect()
            
        pregunta = get_object_or_404(Pregunta, pk=pregunta_id)
        from ..models.talleres import PreguntaTaller
        
        if action == 'add':
            # Si el taller no tiene tema y la pregunta agregada sí tiene, auto-vincular tema
            if not taller.tema and pregunta.tema:
                taller.tema = pregunta.tema
                taller.save(update_fields=['tema'])

            # Verificar si ya existe para no duplicar
            if not PreguntaTaller.objects.filter(taller=taller, pregunta=pregunta).exists():
                # Asignar un orden base (al final)
                ultimo_orden = PreguntaTaller.objects.filter(taller=taller).order_by('-orden').first()
                nuevo_orden = ultimo_orden.orden + 1 if ultimo_orden else 1
                PreguntaTaller.objects.create(taller=taller, pregunta=pregunta, orden=nuevo_orden)
                messages.success(request, f"Pregunta '{pregunta.enunciado[:30]}...' añadida al taller.")
        
        elif action == 'remove':
            relacion = PreguntaTaller.objects.filter(taller=taller, pregunta=pregunta).first()
            if relacion:
                relacion.delete()
                messages.warning(request, f"Pregunta removida del taller.")
                
        return _get_redirect()

from django.utils import timezone
from django.contrib.auth.mixins import LoginRequiredMixin
from ..models.talleres import IntentoTaller, RespuestaTaller
from ..models.banco import Opcion

def es_personal_docente_o_staff(user):
    if not user.is_authenticated:
        return False
    group_names = set(user.groups.values_list('name', flat=True))
    return (
        user.is_superuser or 
        user.is_staff or 
        'Profesor' in group_names or 
        'Teacher' in group_names or 
        'CoordinadorDepartamental' in group_names or 
        'SecretariaAcademica' in group_names
    )

class TallerResolverView(LoginRequiredMixin, ProgramaVisibilidadMixin, TemplateView):
    template_name = 'evaluaciones/taller_resolver.html'

    def _resolver_programa(self):
        self.taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        return self.taller.modulo.ciclo.programa if (self.taller.modulo and self.taller.modulo.ciclo) else None

    def _resolver_ciclo(self):
        self.taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        return self.taller.modulo.ciclo if (self.taller.modulo and self.taller.modulo.ciclo) else None

    def _resolver_modulo(self):
        self.taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        return self.taller.modulo

    def dispatch(self, request, *args, **kwargs):
        taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        user = request.user
        
        # 1. Si es docente o staff, se le permite acceso en Modo Vista Previa
        if es_personal_docente_o_staff(user):
            return super().dispatch(request, *args, **kwargs)

        # 2. Si es estudiante presencial (grupo Student), verificar asistencia a clase física si el taller fue asignado a su grupo
        if user.groups.filter(name='Student').exists():
            from ..models.talleres import AsignacionTallerGrupo
            from academico.models import Asistencia
            
            alumno = getattr(user, 'perfil_alumno', None)
            if alumno and alumno.grupos_ids:
                asignaciones = AsignacionTallerGrupo.objects.filter(taller=taller, grupo_id__in=alumno.grupos_ids, activo=True)
                if asignaciones.exists():
                    # Verificar si registra asistencia presencial a la clase de alguno de sus grupos
                    tiene_asistencia = Asistencia.objects.filter(alumno=alumno, clase__grupo_id__in=alumno.grupos_ids, asistio=True).exists()
                    if not tiene_asistencia:
                        messages.error(request, "Acceso Restringido: Debes contar con asistencia confirmada a tu clase presencial para presentar este examen/taller.")
                        return redirect('evaluaciones:taller_detail', pk=taller.pk)

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        context['taller'] = taller
        preguntas_taller = taller.preguntas_taller.select_related(
            'pregunta', 'pregunta__tema', 'pregunta__bloque_contexto'
        ).prefetch_related(
            'pregunta__opciones',
            'pregunta__imagenes',
            'pregunta__bloque_contexto__imagenes'
        ).all()
        context['preguntas'] = preguntas_taller
        context['grupos'] = agrupar_por_bloque(preguntas_taller, get_pregunta=lambda pt: pt.pregunta)
        
        # Modo Lectura para docentes / staff
        es_docente = es_personal_docente_o_staff(self.request.user)
        context['modo_lectura'] = es_docente
        
        # Verificar intentos previos
        intentos = IntentoTaller.objects.filter(usuario=self.request.user, taller=taller)
        context['intentos_realizados'] = intentos.count()
        context['puede_intentar'] = (intentos.count() < taller.intentos_permitidos) or es_docente
        context['intentos'] = intentos.order_by('-fecha_inicio')
        
        return context

    def post(self, request, *args, **kwargs):
        taller = get_object_or_404(Taller, pk=self.kwargs['pk'])
        
        # En modo lectura/vista previa docente, no crear intentos
        if es_personal_docente_o_staff(request.user):
            messages.info(request, "Vista Previa de Docente: Las respuestas introducidas no generan calificaciones ni intentos registrados.")
            return redirect('evaluaciones:taller_detail', pk=taller.pk)

        # Verificar si tiene intentos disponibles
        intentos_realizados = IntentoTaller.objects.filter(usuario=request.user, taller=taller).count()
        if intentos_realizados >= taller.intentos_permitidos:
            messages.error(request, "Ya has superado el límite de intentos permitidos para este taller.")
            return redirect('evaluaciones:taller_detail', pk=taller.pk)

        # Crear nuevo intento
        intento = IntentoTaller.objects.create(
            usuario=request.user,
            taller=taller
        )

        preguntas_taller = taller.preguntas_taller.select_related('pregunta').all()
        total_preguntas = preguntas_taller.count()
        respuestas_correctas = 0

        for pt in preguntas_taller:
            pregunta = pt.pregunta
            opcion_id = request.POST.get(f'pregunta_{pregunta.id}')
            
            if opcion_id:
                try:
                    opcion_seleccionada = Opcion.objects.get(id=opcion_id, pregunta=pregunta)
                    es_correcta = opcion_seleccionada.es_correcta
                    if es_correcta:
                        respuestas_correctas += 1
                        
                    RespuestaTaller.objects.create(
                        intento=intento,
                        pregunta=pregunta,
                        opcion_seleccionada=opcion_seleccionada,
                        es_correcta=es_correcta
                    )
                except Opcion.DoesNotExist:
                    pass

        # Calcular puntaje final
        if total_preguntas > 0:
            puntaje = (respuestas_correctas / total_preguntas) * 100
        else:
            puntaje = 0
            
        intento.puntaje_porcentaje = puntaje
        intento.fecha_fin = timezone.now()
        intento.save()

        messages.success(request, f"Taller completado. Tu puntaje fue: {puntaje:.2f}%")
        return redirect('evaluaciones:taller_detail', pk=taller.pk)

class TallerIntentoDetailView(LoginRequiredMixin, DetailView):
    model = IntentoTaller
    template_name = 'evaluaciones/taller_intento_detail.html'
    context_object_name = 'intento'

    def get_queryset(self):
        # Asegurarse de que el usuario solo pueda ver sus propios intentos (a menos que sea admin)
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(usuario=self.request.user)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        intento = self.object
        taller = intento.taller
        context['taller'] = taller
        
        # Recuperar todas las respuestas del intento
        respuestas_qs = intento.respuestas.select_related('pregunta', 'opcion_seleccionada').all()
        # Diccionario para acceder rápido a la respuesta dada por el ID de la pregunta
        respuestas_dict = {r.pregunta_id: r for r in respuestas_qs}
        
        # Opciones correctas pre-cargadas para evitar múltiples queries
        preguntas_ids = taller.preguntas_taller.values_list('pregunta_id', flat=True)
        opciones_correctas_qs = Opcion.objects.filter(
            pregunta_id__in=preguntas_ids, 
            es_correcta=True
        )
        opciones_correctas_dict = {oc.pregunta_id: oc for oc in opciones_correctas_qs}
        
        # Verificar si mostramos la respuesta correcta (solucionario):
        # - Docentes / staff / superuser siempre ven respuestas.
        # - Si el intento corresponde a una clase presencial (`intento.clase`):
        #   se rige por `clase.taller_notas_liberadas` (al liberar notas el profe,
        #   se muestran las respuestas correctas aunque `taller.intentos_permitidos > 1`).
        # - Si es taller virtual (sin clase presencial):
        #   se muestran al agotar `taller.intentos_permitidos`.
        if es_personal_docente_o_staff(self.request.user):
            mostrar_respuestas = True
        elif intento.clase_id:
            mostrar_respuestas = bool(intento.clase.taller_notas_liberadas)
        else:
            intentos_realizados = IntentoTaller.objects.filter(
                usuario=self.request.user, taller=taller, fecha_fin__isnull=False
            ).count()
            mostrar_respuestas = intentos_realizados >= taller.intentos_permitidos
        context['mostrar_respuestas'] = mostrar_respuestas
        context['es_taller_presencial'] = bool(intento.clase_id)

        # Estructurar los datos para la plantilla
        detalles_preguntas = []
        preguntas_taller = taller.preguntas_taller.select_related(
            'pregunta', 'pregunta__tema', 'pregunta__bloque_contexto'
        ).prefetch_related('pregunta__opciones', 'pregunta__bloque_contexto__imagenes')
        
        for pt in preguntas_taller:
            pregunta = pt.pregunta
            respuesta_dada = respuestas_dict.get(pregunta.id)
            opcion_correcta = opciones_correctas_dict.get(pregunta.id)
            
            detalles_preguntas.append({
                'pregunta': pregunta,
                'opciones': pregunta.opciones.all(),
                'respuesta_dada': respuesta_dada,
                'opcion_correcta': opcion_correcta if mostrar_respuestas else None,
                'fue_correcta': respuesta_dada.es_correcta if respuesta_dada else False,
                'omitida': respuesta_dada is None
            })
            
        context['detalles_preguntas'] = detalles_preguntas
        context['grupos'] = agrupar_por_bloque(detalles_preguntas, get_pregunta=lambda d: d['pregunta'])
        return context

class TallerSolucionView(LoginRequiredMixin, DetailView):
    """
    Despliega la secuencia de respuestas correctas del Taller
    (Para uso de profesores o estudiantes que agotaron sus intentos)
    """
    model = Taller
    template_name = 'evaluaciones/taller_solucion.html'
    context_object_name = 'taller'

    def dispatch(self, request, *args, **kwargs):
        taller = self.get_object()
        
        if not es_personal_docente_o_staff(request.user):
            tiene_liberacion_presencial = IntentoTaller.objects.filter(
                usuario=request.user,
                taller=taller,
                fecha_fin__isnull=False,
                clase__taller_notas_liberadas=True
            ).exists()
            intentos_realizados = IntentoTaller.objects.filter(
                usuario=request.user, taller=taller, fecha_fin__isnull=False
            ).count()
            if not tiene_liberacion_presencial and intentos_realizados < taller.intentos_permitidos:
                messages.warning(request, f"¡Atención! La solución oficial solo estará disponible cuando consumas tus {taller.intentos_permitidos} intentos permitidos.")
                return redirect('evaluaciones:taller_detail', pk=taller.pk)
                
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        taller = self.object
        
        detalles_preguntas = []
        preguntas_taller = taller.preguntas_taller.select_related(
            'pregunta', 'pregunta__tema', 'pregunta__bloque_contexto'
        ).prefetch_related('pregunta__opciones', 'pregunta__bloque_contexto__imagenes').all()
        
        for pt in preguntas_taller:
            pregunta = pt.pregunta
            opciones = pregunta.opciones.all()
            opcion_correcta = next((o for o in opciones if o.es_correcta), None)
            
            detalles_preguntas.append({
                'pregunta': pregunta,
                'opciones': opciones,
                'opcion_correcta': opcion_correcta,
            })
            
        context['detalles_preguntas'] = detalles_preguntas
        context['grupos'] = agrupar_por_bloque(detalles_preguntas, get_pregunta=lambda d: d['pregunta'])
        return context

class TallerLecturaView(LoginRequiredMixin, DetailView):
    """
    Modo de Taller en lista (Lectura). 
    Muestra las preguntas pero NO permite enviar ni evalúa (no crea IntentoTaller).
    Ideal para perfiles futuros que solo pueden ver el contenido.
    """
    model = Taller
    template_name = 'evaluaciones/taller_lectura.html'
    context_object_name = 'taller'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        taller = self.object
        preguntas_lectura = taller.preguntas_taller.select_related(
            'pregunta', 'pregunta__tema', 'pregunta__bloque_contexto'
        ).prefetch_related('pregunta__opciones', 'pregunta__bloque_contexto__imagenes').all()
        context['preguntas'] = preguntas_lectura
        context['grupos'] = agrupar_por_bloque(preguntas_lectura, get_pregunta=lambda pt: pt.pregunta)
        return context

class TallerPDFView(LoginRequiredMixin, DetailView):
    """
    Vista de descarga e impresión en formato PDF del taller.
    Exclusiva para personal docente, directivos o administradores (no estudiantes).
    """
    model = Taller
    template_name = 'evaluaciones/taller_pdf.html'
    context_object_name = 'taller'

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect('usuarios:login')
        # Restricción estricta: Bloqueado para cuentas de estudiante
        if user.es_estudiante and not (user.is_staff or user.is_superuser or user.es_docente):
            messages.error(request, 'La descarga e impresión en PDF del taller está reservada exclusivamente para el equipo docente y directivo.')
            return redirect('evaluaciones:taller_detail', pk=kwargs.get('pk'))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        taller = self.object
        preguntas_taller = taller.preguntas_taller.select_related(
            'pregunta', 'pregunta__tema', 'pregunta__bloque_contexto'
        ).prefetch_related('pregunta__opciones', 'pregunta__bloque_contexto__imagenes').all()
        letras = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
        for pt in preguntas_taller:
            for idx, op in enumerate(pt.pregunta.opciones.all()):
                op.letra = letras[idx] if idx < len(letras) else str(idx + 1)

        context['preguntas'] = preguntas_taller
        context['grupos'] = agrupar_por_bloque(preguntas_taller, get_pregunta=lambda pt: pt.pregunta)
        context['incluir_solucionario'] = self.request.GET.get('solucionario') == '1'
        return context



from django.views.generic import ListView
from curriculo.models import Materia, Tema

class TallerListView(ListView):
    model = Taller
    template_name = 'evaluaciones/taller_list.html'
    context_object_name = 'talleres'
    paginate_by = 12

    def get_queryset(self):
        qs = super().get_queryset().select_related('modulo', 'tema', 'tema__materia', 'creador')
        q = self.request.GET.get('q', '')
        materia_id = self.request.GET.get('materia')
        tema_id = self.request.GET.get('tema')
        
        if q:
            qs = qs.filter(titulo__icontains=q)
        if materia_id:
            qs = qs.filter(tema__materia_id=materia_id)
        if tema_id:
            qs = qs.filter(tema_id=tema_id)
            
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['materias'] = Materia.objects.all().order_by('nombre')
        context['temas'] = Tema.objects.select_related('materia').all().order_by('materia__nombre', 'nombre')
        context['q_val'] = self.request.GET.get('q', '')
        context['materia_val'] = self.request.GET.get('materia', '')
        context['tema_val'] = self.request.GET.get('tema', '')
        context['puede_editar'] = es_personal_docente_o_staff(self.request.user)
        return context
