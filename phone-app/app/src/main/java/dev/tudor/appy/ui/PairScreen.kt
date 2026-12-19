package dev.tudor.appy.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

const val DEFAULT_ADDRESS = "yeyeye:8005"

/**
 * First run (and after Unpair): the laptop's address and the 6-digit code Appy says. [notice] is
 * the conversation's current notice: one coming in means the attempt is over (it failed).
 */
@Composable
fun PairScreen(address: String, notice: String?, onPair: (address: String, code: String) -> Unit) {
    var addr by rememberSaveable { mutableStateOf(address.ifBlank { DEFAULT_ADDRESS }) }
    var code by rememberSaveable { mutableStateOf("") }
    var busy by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(notice) { if (notice != null) busy = false }

    val ready = !busy && addr.isNotBlank() && code.length == 6
    val pair = {
        if (ready) {
            busy = true
            onPair(addr, code)
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Spacer(Modifier.height(24.dp))
        Text("Appy", style = MaterialTheme.typography.displaySmall)
        OutlinedTextField(
            value = addr,
            onValueChange = { addr = it },
            label = { Text("Address") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = code,
            onValueChange = { v -> code = v.filter(Char::isDigit).take(6) },
            label = { Text("Code") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { pair() }),
            modifier = Modifier.fillMaxWidth(),
        )
        Text(
            "Say \"pair the phone\" to Appy for a code.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Button(onClick = pair, enabled = ready, modifier = Modifier.align(Alignment.CenterHorizontally)) {
            Text(if (busy) "PAIRING…" else "PAIR")
        }
    }
}
