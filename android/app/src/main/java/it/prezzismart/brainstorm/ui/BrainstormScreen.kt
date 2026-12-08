package it.prezzismart.brainstorm.ui

import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.EaseInOutSine
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import it.prezzismart.brainstorm.net.GatewayEvent
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val BgDark = Color(0xFF0D1117)
private val CardDark = Color(0xFF161B22)
private val AccentGreen = Color(0xFF10B981)
private val AccentRed = Color(0xFFEF4444)
private val AccentAmber = Color(0xFFF59E0B)
private val AccentBlue = Color(0xFF3B82F6)
private val BrandYellow = Color(0xFFF5CE00)
private val TextPrimary = Color(0xFFF3F4F6)
private val TextSecondary = Color(0xFF9CA3AF)

@Composable
fun BrainstormScreen(
    controller: BrainstormController,
    hasMicPermission: Boolean,
    requestMicPermission: () -> Unit,
    onModeChange: () -> Unit = {},
    onOpenDrawer: () -> Unit = {},
    coach: Boolean = false
) {
    val listState = rememberLazyListState()

    // All'ingresso/uscita della Modalità Coach: set idempotente del prompt coach.
    // Il Coach lavora SEMPRE in mani libere (suggerimenti live a ogni frase detta):
    // all'ingresso forza le mani libere ON, all'uscita ripristina lo stato precedente.
    LaunchedEffect(coach, hasMicPermission) {
        if (coach) {
            controller.startCoach()
            controller.enterCoachHandsFree(hasMicPermission, requestMicPermission)
        } else {
            controller.stopCoach()
            controller.exitCoachHandsFree()
        }
    }

    LaunchedEffect(
        controller.messages.size,
        controller.liveAssistantText,
        controller.productCardController.cards.size
    ) {
        // Le schede di ricerca (coach/copilot) sono un elemento in più nel flow:
        // contatele nello scroll così l'ultima risposta resta visibile.
        val cardItem = if (controller.productCardController.cards.isNotEmpty()) 1 else 0
        val total = controller.messages.size +
            (if (controller.liveAssistantText.isNotEmpty()) 1 else 0) +
            cardItem
        if (total > 0) {
            listState.animateScrollToItem(total - 1)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(BgDark)
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(horizontal = 16.dp, vertical = 12.dp)
    ) {
        // Top bar: solo brand + hamburger (i controlli sono nel menu a tendina)
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column {
                Text(
                    text = if (coach) "Coach di vendita" else "Brainstorm Voice",
                    color = TextPrimary,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.SemiBold
                )
                Text(
                    text = when {
                        coach -> "🎯 Suggerimenti in tempo reale"
                        controller.provider == "local_4090" -> "RTX 4090 Locale"
                        controller.provider == "antigravity" -> "Antigravity AI Pro"
                        else -> "Cloud API"
                    },
                    color = if (coach) BrandYellow else AccentGreen,
                    fontSize = 12.sp
                )
            }
            IconButton(onClick = onOpenDrawer) {
                Text("☰", fontSize = 28.sp, color = TextPrimary)
            }
        }

        Spacer(modifier = Modifier.height(8.dp))

        // Trascrizione compatta
        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            items(controller.messages) { msg ->
                Bubble(isUser = msg.isUser, text = msg.text)
            }
            if (controller.liveAssistantText.isNotEmpty()) {
                item {
                    Bubble(isUser = false, text = controller.liveAssistantText)
                }
            }
            // Schede prodotto della ricerca (Coach/copilot): arrivano aggregate
            // da search.results. A schermo mostra tutti i dati (fornitori inclusi);
            // la vocale ne dice solo il valore, mai i nomi.
            if (controller.productCardController.cards.isNotEmpty()) {
                item {
                    CoachProductCards(
                        cards = controller.productCardController.cards,
                        query = controller.productCardController.query,
                        total = controller.productCardController.total,
                        onCardClick = {}
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(12.dp))

        // Chip modalita' Mani Libere (VAD + barge-in)
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.Center
        ) {
            FilterChip(
                selected = controller.handsFreeEnabled,
                onClick = { controller.toggleHandsFree(hasMicPermission, requestMicPermission) },
                label = {
                    Text(
                        text = when {
                            controller.handsFreeEnabled && controller.handsFreeActive -> "MANI LIBERE • ON"
                            controller.handsFreeEnabled -> "MANI LIBERE • PAUSA"
                            else -> "MANI LIBERE"
                        },
                        fontSize = 12.sp
                    )
                },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = AccentBlue,
                    selectedLabelColor = Color.White
                )
            )
        }

        Spacer(modifier = Modifier.height(10.dp))

        // Indicatore stato + eventuale frase riempitiva
        Text(
            text = controller.fillerSubtitle ?: controller.statusMessage,
            color = if (controller.fillerSubtitle != null) AccentAmber else TextSecondary,
            fontSize = 13.sp,
            fontStyle = if (controller.fillerSubtitle != null) FontStyle.Italic else FontStyle.Normal,
            textAlign = TextAlign.Center,
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 16.dp)
        )

        // Pulsante centrale Tap-to-Talk
        val btnColor = when (controller.voiceState) {
            VoiceState.DISCONNECTED -> Color(0xFF374151)
            VoiceState.IDLE -> if (controller.handsFreeEnabled && !controller.handsFreeActive) Color(0xFF374151) else AccentGreen
            VoiceState.LISTENING -> AccentRed
            VoiceState.THINKING -> AccentAmber
            VoiceState.SPEAKING -> AccentBlue
        }
        val btnLabel = when {
            controller.handsFreeEnabled && controller.voiceState == VoiceState.IDLE && controller.handsFreeActive -> "MUT"
            controller.handsFreeEnabled && controller.voiceState == VoiceState.IDLE -> "ON"
            else -> when (controller.voiceState) {
                VoiceState.DISCONNECTED -> "CONNETTI"
                VoiceState.IDLE -> "PARLA"
                VoiceState.LISTENING -> "INVIA"
                VoiceState.THINKING -> "STOP"
                VoiceState.SPEAKING -> "STOP"
            }
        }
        // Respiro quando la voce parla (SPEAKING): pulsazione continua e ritmica.
        val speakTransition = rememberInfiniteTransition(label = "speakTransition")
        val breathe by speakTransition.animateFloat(
            initialValue = 1f,
            targetValue = 1.14f,
            animationSpec = infiniteRepeatable(
                animation = tween(durationMillis = 700, easing = EaseInOutSine),
                repeatMode = RepeatMode.Reverse
            ),
            label = "speakBreathe"
        )
        val speakScale = if (controller.voiceState == VoiceState.SPEAKING) breathe else 1f

        // Pulsazione del microfono durante l'ascolto (LISTENING).
        val micScale by animateFloatAsState(
            targetValue = if (controller.voiceState == VoiceState.LISTENING ||
                (controller.handsFreeActive && controller.voiceState == VoiceState.IDLE)
            ) {
                1f + (controller.micLevel * 0.16f)
            } else {
                1f
            },
            label = "micPulse"
        )
        val pulseScale = speakScale * micScale

        Box(
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 16.dp),
            contentAlignment = Alignment.Center
        ) {
            Box(
                modifier = Modifier
                    .size(136.dp)
                    .scale(pulseScale)
                    .clip(CircleShape)
                    .background(btnColor)
                    .clickable {
                        controller.onMainButtonTap(hasMicPermission, requestMicPermission)
                    },
                contentAlignment = Alignment.Center
            ) {
                Text(
                    text = btnLabel,
                    color = Color.White,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Bold
                )
            }
        }
    }

    if (controller.showEndSessionDialog) {
        AlertDialog(
            onDismissRequest = { controller.showEndSessionDialog = false },
            title = { Text("Salvare i punti salienti?") },
            text = { Text("Vuoi creare una nota Markdown di questo brainstorming prima di chiudere la sessione?") },
            confirmButton = {
                Button(
                    onClick = { controller.saveAndResetSession() },
                    colors = ButtonDefaults.buttonColors(containerColor = AccentGreen)
                ) {
                    Text("Salva e chiudi")
                }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = { controller.resetSession() }) {
                        Text("Scarta", color = AccentRed)
                    }
                    TextButton(onClick = { controller.showEndSessionDialog = false }) {
                        Text("Annulla")
                    }
                }
            }
        )
    }

    if (controller.showSettingsDialog) {
        SettingsDialog(
            currentUrl = controller.gatewayUrl,
            currentProvider = controller.provider,
            currentVoice = controller.voice,
            currentFillers = controller.fillersEnabled,
            availableProviders = controller.availableProviders,
            onDismiss = { controller.showSettingsDialog = false },
            onSave = { url, prov, voice, fillers ->
                controller.showSettingsDialog = false
                controller.updateSettings(url, prov, voice, fillers)
            }
        )
    }

    if (controller.writeProposal != null) {
        WriteProposalDialog(
            proposal = controller.writeProposal!!,
            onConfirm = { controller.confirmWriteProposal() },
            onDeny = { controller.denyWriteProposal() }
        )
    }
}

@Composable
private fun Bubble(isUser: Boolean, text: String) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = if (isUser) Arrangement.End else Arrangement.Start
    ) {
        Surface(
            color = if (isUser) Color(0xFF1E3A5F) else CardDark,
            shape = RoundedCornerShape(14.dp),
            modifier = Modifier.fillMaxWidth(0.86f)
        ) {
            Text(
                text = text,
                color = TextPrimary,
                fontSize = 15.sp,
                lineHeight = 20.sp,
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp)
            )
        }
    }
}

/** Etichetta breve per il picker dinamico (il label gateway può essere lungo). */
private fun shortProviderLabel(p: GatewayEvent.ProviderInfo): String = when (p.id) {
    "local_4090" -> "4090 Locale"
    "cloud" -> "Cloud"
    "antigravity" -> "Antigravity"
    else -> p.label.take(16)
}

@Composable
private fun SettingsDialog(
    currentUrl: String,
    currentProvider: String,
    currentVoice: String,
    currentFillers: Boolean,
    availableProviders: List<GatewayEvent.ProviderInfo> = emptyList(),
    onDismiss: () -> Unit,
    onSave: (String, String, String, Boolean) -> Unit
) {
    var url by remember { mutableStateOf(currentUrl) }
    var provider by remember { mutableStateOf(currentProvider) }
    var voice by remember { mutableStateOf(currentVoice) }
    var fillers by remember { mutableStateOf(currentFillers) }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Impostazioni Gateway") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedTextField(
                    value = url,
                    onValueChange = { url = it },
                    label = { Text("WebSocket URL") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )

                Text("Motore AI", fontWeight = FontWeight.Medium, fontSize = 13.sp)
                if (availableProviders.isNotEmpty()) {
                    // Picker DINAMICO (A1 §14.6): il gateway dichiara i provider
                    // in session.ready; rollback lato server senza rilascio APK.
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier.horizontalScroll(rememberScrollState())
                    ) {
                        availableProviders.forEach { p ->
                            FilterChip(
                                selected = provider == p.id,
                                onClick = { if (p.configured) provider = p.id },
                                enabled = p.configured,
                                label = { Text(shortProviderLabel(p)) }
                            )
                        }
                    }
                } else {
                    // Fallback locale: gateway vecchio/senza lista provider.
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilterChip(
                            selected = provider == "local_4090",
                            onClick = { provider = "local_4090" },
                            label = { Text("4090 Locale") }
                        )
                        FilterChip(
                            selected = provider == "cloud",
                            onClick = { provider = "cloud" },
                            label = { Text("Cloud") }
                        )
                    }
                }

                Text("Voce", fontWeight = FontWeight.Medium, fontSize = 13.sp)
                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.horizontalScroll(rememberScrollState())
                ) {
                    FilterChip(
                        selected = voice == "nicola",
                        onClick = { voice = "nicola" },
                        label = { Text("Nicola") }
                    )
                    FilterChip(
                        selected = voice == "sara",
                        onClick = { voice = "sara" },
                        label = { Text("Sara") }
                    )
                    FilterChip(
                        selected = voice == "jerry",
                        onClick = { voice = "jerry" },
                        label = { Text("Jerry") }
                    )
                    FilterChip(
                        selected = voice == "giorgetta",
                        onClick = { voice = "giorgetta" },
                        label = { Text("Giorgetta") }
                    )
                    FilterChip(
                        selected = voice == BrainstormController.VOICE_NONE,
                        onClick = { voice = BrainstormController.VOICE_NONE },
                        label = { Text("Nessuna") }
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text("Frasi riempitive (attesa)", fontSize = 14.sp)
                    Switch(checked = fillers, onCheckedChange = { fillers = it })
                }
            }
        },
        confirmButton = {
            Button(onClick = { onSave(url, provider, voice, fillers) }) {
                Text("Applica")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Annulla")
            }
        }
    )
}

@Composable
private fun WriteProposalDialog(
    proposal: WriteProposalData,
    onConfirm: () -> Unit,
    onDeny: () -> Unit
) {
    val kind = when (proposal.action) {
        "journal" -> "Journal"
        "project" -> if (proposal.newFile) "Nuovo progetto" else "Progetto"
        else -> "Documento"
    }
    AlertDialog(
        onDismissRequest = { onDeny() },
        title = { Text("Salva in $kind") },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth(0.92f)
                    .verticalScroll(rememberScrollState())
                    .padding(vertical = 4.dp)
            ) {
                if (proposal.newFile) {
                    Text(
                        "Creerai un nuovo file di progetto. Controlla il testo prima di salvare.",
                        fontSize = 13.sp,
                        color = TextSecondary,
                        modifier = Modifier.padding(bottom = 8.dp)
                    )
                }
                Text(
                    text = proposal.content,
                    fontSize = 14.sp,
                    color = TextPrimary,
                    lineHeight = 20.sp
                )
            }
        },
        confirmButton = {
            Button(
                onClick = onConfirm,
                colors = ButtonDefaults.buttonColors(containerColor = AccentGreen)
            ) {
                Text("Conferma e salva")
            }
        },
        dismissButton = {
            TextButton(onClick = onDeny) {
                Text("Annulla", color = AccentRed)
            }
        }
    )
}
